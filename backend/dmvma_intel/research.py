"""Web research orchestration: targets → robots → map (cached) → page selection →
scrape (cached) → content snapshots, with run tracking, usage records and a summary.

Design principles:
- **Idempotent, cache-first steps.** A map or page younger than its TTL is reused (a
  recorded cache hit, 0 credits). Re-running a command never pays twice for the same work.
- **Recovery from durable state.** There is no separate task table: an interrupted run is
  resumed by running again with ``--resume``; finished orgs/pages are fresh cache hits, and
  the budget is rebuilt from the usage already recorded for that run.
- **Change detection.** Snapshots are keyed by (page, content hash). Unchanged content only
  refreshes ``last_seen_at``; changed content adds a row, so history is preserved.
- **Partial failure is normal.** One unreachable site or page never stops the run; only a
  budget cap or a fatal provider error (bad key, no credits) does.
- **Untrusted content.** Scraped markdown is stored as data and never interpreted; nothing
  in this module passes it to a model or follows instructions inside it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import Engine, and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dmvma_intel.budget import (
    FIRECRAWL_CREDITS,
    OPENAI_CALLS,
    OPENAI_USD,
    BudgetExceeded,
    BudgetGuard,
    Meters,
    UsageEvent,
)
from dmvma_intel.clients import FirecrawlAPI, MapLink, ScrapedPage
from dmvma_intel.config import AppConfig, DetectionConfig, ResearchConfig, RunPreset
from dmvma_intel.db import session_scope
from dmvma_intel.firecrawl_client import scrape_credits
from dmvma_intel.models import (
    ContentSnapshot,
    Organization,
    ResearchRun,
    SiteMap,
    SourcePage,
    UsageRecord,
)
from dmvma_intel.normalize import domain_of, is_social_url, normalize_name, normalize_url
from dmvma_intel.pages import PageChoice, Selection, select_pages, unsafe_reason
from dmvma_intel.ranking import needs_dmvma_clarification
from dmvma_intel.retry import ProviderError, RetryPolicy, call_with_retries
from dmvma_intel.robots import RobotsPolicy

log = logging.getLogger(__name__)
MIN_CONTENT_CHARS = 50
UNLIMITED = float("inf")


def utcnow() -> datetime:
    return datetime.now(UTC)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(markdown: str) -> str:
    """Hash of normalized content: Unicode NFC, LF newlines, no trailing whitespace."""
    text = unicodedata.normalize("NFC", markdown).replace("\r\n", "\n").replace("\r", "\n")
    return sha256_text("\n".join(line.rstrip() for line in text.split("\n")).strip())


def links_hash(links: Sequence[MapLink]) -> str:
    return sha256_text(json.dumps(sorted((link.url, link.title or "") for link in links)))


# --- Targets ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    org_id: int
    name: str
    website: str | None
    is_reference: bool = False
    candidates: tuple[str, ...] = ()  # owner-verified URLs the site map may miss


class TargetError(ValueError):
    pass


def _candidates(org: Organization) -> tuple[str, ...]:
    return tuple((org.validation or {}).get("candidate_urls") or ())


def target_for(org: Organization) -> Target:
    return Target(org.id, org.canonical_name, org.website_url, org.is_reference, _candidates(org))


def automated_research_blocked(org: Organization) -> str | None:
    """Why automated research must not touch this record (None = allowed)."""
    if org.research_mode == "manual":
        return "manual research"
    if org.operating_status == "historical":
        return "historical organization"
    return None


def resolve_targets(
    session: Session,
    preset: RunPreset,
    *,
    pilot_names: Sequence[str] = (),
    names: Sequence[str] = (),
    max_orgs: int,
) -> list[Target]:
    """Organizations for a preset. Records that reference DMVMA itself are never targets;
    manual-research and historical records are skipped (shortlist) or refused (named)."""
    skipped: list[str] = []
    if preset.orgs == "shortlist":
        orgs = list(session.scalars(
            select(Organization).where(Organization.is_shortlisted.is_(True),
                                       Organization.is_reference.is_(False))
            .order_by(Organization.relevance_score.desc(), Organization.normalized_name)))
        if not orgs:
            raise TargetError("No shortlisted organizations: run `rank` first")
        skipped = [o.canonical_name for o in orgs if automated_research_blocked(o)]
        orgs = [o for o in orgs if not automated_research_blocked(o)]
        if skipped:
            log.info("skipping %d manual/historical records", len(skipped))
    else:
        requested = pilot_names if preset.orgs == "pilot" else names
        keys = [normalize_name(n) for n in requested]
        if not keys and preset.orgs == "pilot":
            raise TargetError("No pilot organizations configured in the DMVMA profile")
        if not keys and not preset.include_reference:
            raise TargetError("No organizations given (use --org NAME)")
        pilot_names = requested
        found = {o.normalized_name: o for o in session.scalars(
            select(Organization).where(Organization.normalized_name.in_(keys)))}
        missing = [n for n, k in zip(pilot_names, keys, strict=True) if k not in found]
        if missing:
            raise TargetError(f"Organizations not found: {missing}")
        orgs = [found[k] for k in keys]
        blocked = [f"{o.canonical_name} ({why})" for o in orgs
                   if (why := automated_research_blocked(o))]
        if blocked:
            raise TargetError(f"Not eligible for automated research: {blocked}")
    excluded = [o.canonical_name for o in orgs if needs_dmvma_clarification(o.data_conflicts)
                or o.is_reference]
    if excluded:
        raise TargetError(f"Excluded records cannot be research targets: {excluded}")
    targets = [target_for(o) for o in orgs]
    if preset.include_reference:
        ref = session.scalar(select(Organization).where(Organization.is_reference.is_(True)))
        if ref is None or not ref.website_url:
            raise TargetError("The DMVMA reference organization has no public website")
        targets.append(target_for(ref))
    if len(targets) > max_orgs:
        raise TargetError(f"{len(targets)} organizations exceed the per-run limit {max_orgs}")
    return targets


# --- Runs and usage records --------------------------------------------------------------------


def start_run(engine: Engine, *, kind: str, dry_run: bool, config: dict[str, Any],
              caps: Meters, triggered_by: str = "cli") -> int:
    with session_scope(engine) as s:
        run = ResearchRun(kind=kind, status="running", dry_run=dry_run, triggered_by=triggered_by,
                          config=config, caps=_json_meters(caps))
        s.add(run)
        s.flush()
        return run.id


def load_run(engine: Engine, run_id: int) -> ResearchRun:
    with session_scope(engine) as s:
        run = s.get(ResearchRun, run_id)
        if run is None:
            raise TargetError(f"Run {run_id} not found")
        if run.status == "succeeded":
            raise TargetError(f"Run {run_id} already succeeded; nothing to resume")
        if run.dry_run:
            raise TargetError(f"Run {run_id} was a dry run; start a new run instead")
        run.status = "running"
        run.error = None
        run.finished_at = None
        s.expunge(run)
        return run


def finish_run(engine: Engine, run_id: int, status: str, counts: dict[str, Any],
               error: str | None = None) -> None:
    with session_scope(engine) as s:
        run = s.get(ResearchRun, run_id)
        assert run is not None
        run.status, run.counts, run.error = status, counts, error
        run.finished_at = utcnow()


def spent_for_run(engine: Engine, run_id: int) -> Meters:
    """Billable usage already recorded for a run (used to keep caps across a resume)."""
    with session_scope(engine) as s:
        credits, usd, calls = s.execute(
            select(func.coalesce(func.sum(UsageRecord.credits), 0),
                   func.coalesce(func.sum(UsageRecord.est_cost_usd), 0),
                   func.count().filter(UsageRecord.provider == "openai"))
            .where(UsageRecord.run_id == run_id, UsageRecord.dry_run.is_(False),
                   UsageRecord.cache_hit.is_(False))).one()
    return {FIRECRAWL_CREDITS: float(credits), OPENAI_USD: float(usd), OPENAI_CALLS: float(calls)}


class UsageRecorder:
    """BudgetGuard callback: one ``usage_records`` row per event, committed immediately so
    usage survives a crash (it is the source of truth for resume and reconciliation)."""

    def __init__(self, engine: Engine, run_id: int | None):
        self.engine = engine
        self.run_id = run_id
        self._lock = threading.Lock()

    def __call__(self, event: UsageEvent) -> None:
        ctx = event.context
        record = UsageRecord(
            run_id=self.run_id,
            org_id=ctx.get("org_id"),
            target=ctx.get("target"),
            attempt=ctx.get("attempt"),
            error=event.error,
            provider=event.provider,
            operation=event.operation,
            model=event.model,
            credits=_decimal(event.meters.get(FIRECRAWL_CREDITS)),
            tokens_in=event.tokens_in,
            tokens_out=event.tokens_out,
            est_cost_usd=_decimal(event.meters.get(OPENAI_USD)) or Decimal(0),
            cache_hit=event.cache_hit,
            dry_run=event.dry_run,
            succeeded=event.succeeded,
        )
        with self._lock, session_scope(self.engine) as s:
            s.add(record)


def _decimal(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(round(value, 6)))


def _json_meters(meters: Meters) -> dict[str, float | None]:
    return {k: (None if v == UNLIMITED else v) for k, v in meters.items()}


# --- Cache ---------------------------------------------------------------------------------------


def latest_map(session: Session, org_id: int, root_url: str, fresh_after: datetime,
               map_limit: int) -> SiteMap | None:
    """A cached map is reusable only for the same site root, while fresh, and if it is
    complete: it either did not fill its request limit or was requested with at least the
    current limit (a result that filled a smaller limit may be truncated)."""
    return session.scalar(
        select(SiteMap).where(
            SiteMap.org_id == org_id, SiteMap.root_url == root_url,
            SiteMap.last_seen_at >= fresh_after,
            SiteMap.request_limit.is_not(None),
            or_(SiteMap.request_limit >= map_limit,
                and_(SiteMap.link_count < SiteMap.request_limit)))
        .order_by(SiteMap.last_seen_at.desc(), SiteMap.id.desc()).limit(1))


def store_map(session: Session, org_id: int, run_id: int | None, root_url: str,
              links: Sequence[MapLink], now: datetime,
              request_limit: int | None = None) -> tuple[int, bool]:
    """Insert a new site map, or refresh ``last_seen_at`` if the link set is unchanged."""
    digest = links_hash(links)
    existing = session.scalar(select(SiteMap).where(SiteMap.org_id == org_id,
                                                    SiteMap.links_hash == digest))
    if existing is not None:
        existing.last_seen_at = now
        if request_limit is not None:
            existing.request_limit = max(existing.request_limit or 0, request_limit)
        return existing.id, False
    row = SiteMap(org_id=org_id, run_id=run_id, root_url=root_url,
                  links=[asdict(link) for link in links], link_count=len(links),
                  links_hash=digest, request_limit=request_limit, mapped_at=now,
                  last_seen_at=now)
    session.add(row)
    session.flush()
    return row.id, True


def save_selection(session: Session, org_id: int, selection: Selection,
                   discovered_via: str) -> dict[str, int]:
    """Record the latest selection decision; returns page ids by URL."""
    session.execute(update(SourcePage).where(SourcePage.org_id == org_id)
                    .values(selection_rank=None))
    ids = {}
    for choice in selection.selected:
        values = {"org_id": org_id, "url": choice.url, "normalized_url": choice.url,
                  "page_type": choice.page_type, "discovered_via": discovered_via,
                  "selection_rank": choice.rank, "selection_score": choice.score,
                  "selection_reason": choice.reason[:1000]}
        stmt = insert(SourcePage).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[SourcePage.org_id, SourcePage.normalized_url],
            set_={k: stmt.excluded[k] for k in ("page_type", "selection_rank",
                                                "selection_score", "selection_reason")})
        ids[choice.url] = session.execute(stmt.returning(SourcePage.id)).scalar_one()
    return ids


def fresh_snapshot(session: Session, page_id: int, fresh_after: datetime) -> ContentSnapshot | None:
    return session.scalar(
        select(ContentSnapshot).where(ContentSnapshot.page_id == page_id,
                                      ContentSnapshot.last_seen_at >= fresh_after)
        .order_by(ContentSnapshot.last_seen_at.desc(), ContentSnapshot.id.desc()).limit(1))


def store_snapshot(session: Session, page_id: int, run_id: int | None, page: ScrapedPage,
                   now: datetime) -> tuple[int, str]:
    """Persist scraped content. Returns (snapshot id, 'new' | 'changed' | 'unchanged')."""
    digest = content_hash(page.markdown)
    latest = session.scalar(
        select(ContentSnapshot).where(ContentSnapshot.page_id == page_id)
        .order_by(ContentSnapshot.last_seen_at.desc(), ContentSnapshot.id.desc()).limit(1))
    same = session.scalar(select(ContentSnapshot).where(
        ContentSnapshot.page_id == page_id, ContentSnapshot.content_hash == digest))
    if same is not None:
        same.last_seen_at = now
        return same.id, "unchanged" if latest is same else "changed"
    snap = ContentSnapshot(
        page_id=page_id, run_id=run_id, fetched_at=now, last_seen_at=now,
        http_status=page.status_code, content_hash=digest, title=page.title,
        markdown=page.markdown, char_count=len(page.markdown),
        source_url=str(page.metadata.get("url") or page.url), page_metadata=dict(page.metadata),
    )
    session.add(snap)
    session.flush()
    return snap.id, "changed" if latest is not None else "new"


def _mark_page(session: Session, page_id: int, status: str, now: datetime,
               error: str | None = None, scraped: bool = False) -> None:
    values: dict[str, Any] = {"fetch_status": status, "fetch_error": error,
                              "last_attempt_at": now}
    if scraped:
        values["last_scraped_at"] = now
    session.execute(update(SourcePage).where(SourcePage.id == page_id).values(**values))


def classify_page(page: ScrapedPage) -> str:
    code = page.status_code
    if code in (401, 403, 429):
        return "blocked"
    if code in (404, 410):
        return "not_found"
    if code is not None and code >= 400:
        return "http_error"
    if len(page.markdown.strip()) < MIN_CONTENT_CHARS:
        return "empty"
    return "ok"


# --- Evidence-quality detection ---------------------------------------------------------------

OWNER_PREFIX = "owner:"


def looks_parked(links: Sequence[MapLink]) -> bool:
    """A site map with nothing but the root and a /lander page is a parking signature."""
    paths = {urlsplit(link.url).path.rstrip("/").lower() for link in links}
    return "/lander" in paths and paths <= {"", "/lander"}


def evidence_exclusion(site_url: str, page: ScrapedPage, det: DetectionConfig) -> str | None:
    """Why scraped content must not be used as evidence (None = usable). Rule-based."""
    final = page.metadata.get("url") if isinstance(page.metadata.get("url"), str) else None
    if final and domain_of(final) and domain_of(final) != domain_of(site_url):
        return f"offsite_redirect:{domain_of(final)}"
    text = page.markdown.lower()
    if any(m in text for m in det.parked_markers):
        return "parked_domain"
    if len(page.markdown) <= det.placeholder_max_chars and any(
            m in text for m in det.placeholder_markers):
        return "placeholder_page"
    return None


def historical_markers(page: ScrapedPage, det: DetectionConfig) -> list[str]:
    text = f"{page.title or ''}\n{page.markdown}".lower()
    return [m for m in det.historical_markers if m in text]


def record_org_flag(session: Session, org_id: int, flag: str, evidence: dict[str, Any]) -> None:
    """Add/refresh a rule-based research flag under organizations.validation (for review)."""
    org = session.get(Organization, org_id)
    if org is None:
        return
    validation = dict(org.validation or {})
    flags = dict(validation.get("research_flags") or {})
    old = flags.get(flag) or {}
    if "markers" in old and "markers" in evidence:  # several pages may match: keep them all
        evidence = evidence | {"markers": sorted(set(old["markers"]) | set(evidence["markers"]))}
    flags[flag] = evidence
    validation["research_flags"] = flags
    org.validation = validation  # reassign: JSONB columns are not mutation-tracked


def set_page_exclusion(session: Session, page_id: int, reason: str | None) -> None:
    """Rule-based exclusions are recomputed; an owner exclusion is never overwritten."""
    page = session.get(SourcePage, page_id)
    if page is None or (page.excluded_reason or "").startswith(OWNER_PREFIX):
        return
    page.excluded_reason = reason


def reassess_stored_pages(session: Session, cfg: ResearchConfig,
                          org_ids: Sequence[int] | None = None) -> int:
    """Apply the current detection rules to already-stored snapshots (no requests)."""
    query = select(SourcePage, Organization).join(Organization,
                                                  Organization.id == SourcePage.org_id)
    if org_ids is not None:
        query = query.where(SourcePage.org_id.in_(list(org_ids) or [-1]))
    changed = 0
    for page, org in session.execute(query).all():
        snap = session.scalar(select(ContentSnapshot).where(ContentSnapshot.page_id == page.id)
                              .order_by(ContentSnapshot.last_seen_at.desc()).limit(1))
        if snap is None:
            continue
        scraped = ScrapedPage(url=page.url, markdown=snap.markdown, title=snap.title,
                              status_code=snap.http_status,
                              metadata={"url": snap.source_url or page.url})
        reason = evidence_exclusion(org.website_url or page.url, scraped, cfg.detection)
        if reason != page.excluded_reason and not (page.excluded_reason or "").startswith(
                OWNER_PREFIX):
            page.excluded_reason = reason
            changed += 1
        hits = historical_markers(scraped, cfg.detection)
        if hits:
            record_org_flag(session, org.id, "possibly_historical",
                            {"markers": hits, "url": page.url})
    return changed


# --- Runner --------------------------------------------------------------------------------------

STORED = ("new", "changed", "unchanged", "cached")


@dataclass
class PageOutcome:
    url: str
    page_type: str
    rank: int
    status: str  # new | changed | unchanged | cached | planned | a FETCH_STATUSES failure
    snapshot_id: int | None = None


@dataclass
class OrgOutcome:
    org_id: int
    name: str
    status: str
    map_source: str = "none"  # cache | live | planned | failed | none
    pages: list[PageOutcome] = field(default_factory=list)
    selection: dict[str, Any] | None = None
    note: str = ""


@dataclass
class Freshness:
    map_after: datetime
    page_after: datetime

    @classmethod
    def for_run(cls, cfg: ResearchConfig, now: datetime, *, refresh: bool,
                run_started: datetime | None = None) -> Freshness:
        """``--refresh`` = only content fetched during this run counts as fresh (so a resumed
        refresh run does not re-fetch what it already refreshed)."""
        if refresh:
            start = run_started or now
            return cls(start, start)
        return cls(now - timedelta(days=cfg.cache.map_ttl_days),
                   now - timedelta(days=cfg.cache.page_ttl_days))


class ResearchRunner:
    def __init__(
        self,
        engine: Engine,
        firecrawl: FirecrawlAPI | None,
        guard: BudgetGuard,
        policy: RetryPolicy,
        cfg: ResearchConfig,
        app: AppConfig,
        *,
        run_id: int | None,
        pages_per_org: int,
        freshness: Freshness,
        refresh: bool = False,
        robots: RobotsPolicy | None = None,
        max_workers: int = 2,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        if firecrawl is None and not guard.dry_run:
            raise ValueError("a live run needs a Firecrawl client")
        self.engine, self.fc, self.guard, self.policy = engine, firecrawl, guard, policy
        self.cfg, self.app = cfg, app
        self.run_id, self.pages_per_org, self.freshness = run_id, pages_per_org, freshness
        self.refresh, self.robots, self.max_workers = refresh, robots, max_workers
        self.sleep, self.clock = sleep, clock
        self._stop = threading.Event()
        self.stop_reason: str | None = None
        self._fetch_as: dict[str | None, str] = {}

    @property
    def dry(self) -> bool:
        return self.guard.dry_run

    def run(self, targets: Sequence[Target]) -> list[OrgOutcome]:
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(self._guarded, targets))

    def _halt(self, reason: str) -> None:
        if not self._stop.is_set():
            self.stop_reason = reason
            self._stop.set()

    def _guarded(self, target: Target) -> OrgOutcome:
        if self._stop.is_set():
            return OrgOutcome(target.org_id, target.name, "not_started")
        try:
            return self.research_org(target)
        except BudgetExceeded as exc:
            self._halt(f"budget: {exc}")
            return OrgOutcome(target.org_id, target.name, "stopped_budget", note=str(exc))
        except ProviderError as exc:  # only fatal errors escape research_org
            self._halt(f"fatal provider error: HTTP {exc.status} {exc.code or ''}".strip())
            return OrgOutcome(target.org_id, target.name, "stopped_fatal", note=str(exc))
        except Exception as exc:  # noqa: BLE001 - one org's bug must not kill the run
            log.exception("research failed for org %s", target.org_id)
            return OrgOutcome(target.org_id, target.name, "failed", note=type(exc).__name__)

    # -- one organization --------------------------------------------------------------------

    def research_org(self, t: Target) -> OrgOutcome:
        out = OrgOutcome(t.org_id, t.name, "ok")
        home = normalize_url(t.website)
        if not home:
            out.status = "no_website"
            return out
        if (reason := unsafe_reason(home)) or is_social_url(home):
            out.status, out.note = "invalid_url", reason or "social media URL is not a website"
            return out
        ctx = {"org_id": t.org_id, "target": home}
        delay = 0.0
        if self.robots is not None and not self.dry:
            decision = self.robots.check(home)
            if not decision.allowed:
                out.status, out.note = "robots_disallowed", decision.reason
                return out
            delay = decision.crawl_delay

        links = self._map(t, home, ctx, out)
        if out.map_source == "planned":  # dry run without a cached map: worst-case pages
            for i in range(1, self.pages_per_org + 1):
                self.guard.run(provider="firecrawl", operation="scrape",
                               estimate={FIRECRAWL_CREDITS: self.app.firecrawl_credits.scrape},
                               fn=lambda: None, context={**ctx, "target": f"{home} [page {i}]"})
                out.pages.append(PageOutcome(f"{home} [page {i}]", "unknown", i, "planned"))
            out.status = "planned"
            return out

        if links and looks_parked(links):
            out.status, out.note = "parked_suspected", "site map lists only a /lander page"
            if not self.dry:
                with session_scope(self.engine) as s:
                    record_org_flag(s, t.org_id, "parked_domain_suspected",
                                    {"url": home, "run_id": self.run_id,
                                     "at": self.clock().isoformat()})
            return out

        with session_scope(self.engine) as s:
            known_missing = list(s.scalars(select(SourcePage.url).where(
                SourcePage.org_id == t.org_id, SourcePage.fetch_status == "not_found",
                SourcePage.last_attempt_at >= self.freshness.page_after)))
        selection = select_pages(home, links, self.pages_per_org, self.cfg.page_selection,
                                 verified=t.candidates, known_missing=known_missing)
        self._fetch_as = {normalize_url(c): c for c in t.candidates}
        out.selection = selection.explain()
        page_ids: dict[str, int] = {}
        if not self.dry:
            with session_scope(self.engine) as s:
                page_ids = save_selection(s, t.org_id, selection,
                                          "map" if links else "inventory")
        else:
            with session_scope(self.engine) as s:
                page_ids = {p.url: p.id for p in s.scalars(select(SourcePage).where(
                    SourcePage.org_id == t.org_id))}

        for i, choice in enumerate(selection.selected):
            if self._stop.is_set():
                out.pages.append(PageOutcome(choice.url, choice.page_type, choice.rank,
                                             "not_started"))
                continue
            if i and delay:
                self.sleep(delay)
            out.pages.append(self._page(t, choice, page_ids.get(choice.url)))

        stored = sum(p.status in STORED for p in out.pages)
        planned = sum(p.status == "planned" for p in out.pages)
        if planned:
            out.status = "planned"
        elif stored == len(out.pages) and stored:
            out.status = "ok"
        else:
            out.status = "partial" if stored else "failed"
        return out

    def _map(self, t: Target, home: str, ctx: dict[str, Any], out: OrgOutcome) -> list[MapLink]:
        with session_scope(self.engine) as s:
            cached = latest_map(s, t.org_id, home, self.freshness.map_after,
                                self.cfg.firecrawl.map_limit)
            cached_links = [MapLink(**link) for link in cached.links] if cached else None
        if cached_links is not None:
            self.guard.record_cache_hit("firecrawl", "map", context=ctx)
            out.map_source = "cache"
            return cached_links
        assert self.fc is not None or self.dry
        try:
            links = call_with_retries(
                self.guard, self.policy, provider="firecrawl", operation="map",
                estimate={FIRECRAWL_CREDITS: self.app.firecrawl_credits.map},
                fn=lambda: self.fc.map_site(home, self.cfg.firecrawl.map_limit),  # type: ignore[union-attr]
                context=ctx, should_stop=self._stop.is_set)
        except ProviderError as exc:
            if exc.fatal:
                raise
            # Map failures are common (no sitemap, slow site): research the homepage only.
            out.map_source, out.note = "failed", f"map failed (HTTP {exc.status}); homepage only"
            return []
        if links is None:
            out.map_source = "planned"
            return []
        out.map_source = "live"
        with session_scope(self.engine) as s:
            store_map(s, t.org_id, self.run_id, home, links, self.clock(),
                      self.cfg.firecrawl.map_limit)
        return links

    def _page(self, t: Target, choice: PageChoice, page_id: int | None) -> PageOutcome:
        result = PageOutcome(choice.url, choice.page_type, choice.rank, "planned")
        ctx = {"org_id": t.org_id, "target": choice.url}
        if page_id is not None:
            with session_scope(self.engine) as s:
                snap = fresh_snapshot(s, page_id, self.freshness.page_after)
                if snap is not None:
                    self.guard.record_cache_hit("firecrawl", "scrape", context=ctx)
                    result.status, result.snapshot_id = "cached", snap.id
                    return result
        if self.robots is not None and not self.dry:
            decision = self.robots.check(choice.url)
            if not decision.allowed:
                self._record(page_id, "robots_disallowed", decision.reason)
                result.status = "robots_disallowed"
                return result
        request_url = self._fetch_as.get(choice.url, choice.url)  # verified URLs as given
        try:
            page = call_with_retries(
                self.guard, self.policy, provider="firecrawl", operation="scrape",
                estimate={FIRECRAWL_CREDITS: self.app.firecrawl_credits.scrape},
                fn=lambda: self.fc.scrape(request_url, fresh=self.refresh),  # type: ignore[union-attr]
                measure=scrape_credits, context=ctx, should_stop=self._stop.is_set)
        except ProviderError as exc:
            if exc.fatal:
                raise
            self._record(page_id, "error", f"HTTP {exc.status} {exc.code or ''}".strip())
            result.status = "error"
            return result
        if page is None:
            return result  # dry run: planned
        status = classify_page(page)
        if status != "ok":
            self._record(page_id, status, f"target status {page.status_code}")
            result.status = status
            return result
        now = self.clock()
        with session_scope(self.engine) as s:
            assert page_id is not None
            result.snapshot_id, result.status = store_snapshot(s, page_id, self.run_id, page, now)
            _mark_page(s, page_id, "ok", now, scraped=True)
            det = self.cfg.detection
            set_page_exclusion(s, page_id, evidence_exclusion(t.website or choice.url, page, det))
            if hits := historical_markers(page, det):
                record_org_flag(s, t.org_id, "possibly_historical",
                                {"markers": hits, "url": choice.url, "run_id": self.run_id})
        return result

    def _record(self, page_id: int | None, status: str, error: str | None) -> None:
        if page_id is None or self.dry:
            return
        with session_scope(self.engine) as s:
            _mark_page(s, page_id, status, self.clock(), (error or "")[:200] or None)


# --- Summary ---------------------------------------------------------------------------------


def summarize(engine: Engine, run_id: int | None, outcomes: Sequence[OrgOutcome],
              guard: BudgetGuard) -> dict[str, Any]:
    """Run summary: org/page outcomes, requests, failures, cache-hit rate and spend."""
    ops: dict[str, Counter[str]] = defaultdict(Counter)
    for e in guard.events:
        key = f"{e.provider}.{e.operation}"
        if e.cache_hit:
            ops[key]["cache_hits"] += 1
        elif e.dry_run:
            ops[key]["planned"] += 1
        else:
            ops[key]["attempts"] += 1
            ops[key]["failed_attempts"] += 0 if e.succeeded else 1
            ops[key]["retries"] += 1 if (e.context.get("attempt") or 1) > 1 else 0
    hits = sum(c["cache_hits"] for c in ops.values())
    needed = hits + sum(c["planned"] + c["attempts"] - c["retries"] for c in ops.values())
    pages = Counter(p.status for o in outcomes for p in o.pages)
    return {
        "run_id": run_id,
        "dry_run": guard.dry_run,
        "orgs": dict(Counter(o.status for o in outcomes)),
        "pages": dict(pages),
        "maps": dict(Counter(o.map_source for o in outcomes)),
        "requests": {k: dict(v) for k, v in sorted(ops.items())},
        "cache_hit_rate": round(hits / needed, 3) if needed else None,
        "spent": {m: round(guard.spent(m), 6) for m in (FIRECRAWL_CREDITS, OPENAI_USD,
                                                         OPENAI_CALLS)},
        "per_org": [{"org_id": o.org_id, "name": o.name, "status": o.status,
                     "map": o.map_source, "note": o.note,
                     "pages": dict(Counter(p.status for p in o.pages))} for o in outcomes],
    }
