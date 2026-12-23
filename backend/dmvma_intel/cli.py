"""Command-line entry point for offline pipeline steps.

    python -m dmvma_intel.cli ingest          # workbook -> organizations (idempotent)
    python -m dmvma_intel.cli rank            # rules + keyword baseline -> scores, tiers, shortlist
    python -m dmvma_intel.cli eval-template   # blind 15–20 org labelling sheet (private/)
    python -m dmvma_intel.cli eval-ranking    # metrics once labels are filled in
    python -m dmvma_intel.cli research --preset A          # DRY RUN: plan, caps, estimates
    python -m dmvma_intel.cli research --preset A --live   # billable; needs owner approval
    python -m dmvma_intel.cli research --resume 7 --live   # continue an interrupted run
    python -m dmvma_intel.cli rank-hybrid      # Stage-B ranking from stored embeddings (local)
    python -m dmvma_intel.cli run-summary 7    # usage, failures and cache-hit rate of a run

All outputs containing organizational data are written under the gitignored ``private/``.
    python -m dmvma_intel.cli extract            # Phase 4 DRY RUN: plan + worst-case cost
    python -m dmvma_intel.cli extract --live     # billable; needs owner approval
    python -m dmvma_intel.cli assess [--live]    # Stage B AI evidence assessment
    python -m dmvma_intel.cli review-export      # private review CSV
    python -m dmvma_intel.cli review-import FILE # apply human decisions (all-or-nothing)
    python -m dmvma_intel.cli findings-summary
    python -m dmvma_intel.cli benchmark                 # Phase 5 qualitative benchmark (offline)
    python -m dmvma_intel.cli recommend                 # benchmark + recommendations (offline)
    python -m dmvma_intel.cli recommend-review-export   # private review CSV
    python -m dmvma_intel.cli recommend-review-import FILE
    python -m dmvma_intel.cli strategy-report [--final] # private Markdown + HTML preview

Only ``research --live``, ``extract --live`` and ``assess --live`` call external APIs; every
other command (and every default dry run) is offline.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from dmvma_intel.benchmark import Benchmark, MappingError, build_benchmark, save_benchmark
from dmvma_intel.budget import (
    FIRECRAWL_CREDITS,
    OPENAI_CALLS,
    OPENAI_USD,
    BudgetExceeded,
    BudgetGuard,
    Meters,
    plan_shortfalls,
)
from dmvma_intel.config import (
    REPO_ROOT,
    AppConfig,
    BenchmarkConfig,
    RunPreset,
    get_app_config,
    get_settings,
    load_benchmark_config,
    load_research_config,
)
from dmvma_intel.corrections import CorrectionError, apply_corrections, load_corrections
from dmvma_intel.db import make_engine, session_scope
from dmvma_intel.evaluation import evaluate, load_labels, stratified_sample, write_label_template
from dmvma_intel.evidence import EvidenceSet, collect_evidence
from dmvma_intel.extraction import refresh_evidence_states
from dmvma_intel.ingest import (
    build_records,
    ensure_reference_org,
    read_workbook,
    upsert_organizations,
)
from dmvma_intel.log import configure_logging
from dmvma_intel.models import Organization, ResearchRun
from dmvma_intel.normalize import normalize_name
from dmvma_intel.profile import PRIVATE_DIR, DmvmaProfile, ProfileMissing, load_profile
from dmvma_intel.ranking import (
    CRITERIA,
    Assessment,
    build_shortlist,
    load_ranking_config,
    needs_dmvma_clarification,
    rank_organizations,
    select_pilot,
)
from dmvma_intel.recommendations import (
    Playbook,
    PlaybookError,
    current_recommendations,
    export_recommendation_reviews,
    generate,
    import_recommendation_reviews,
    load_playbook,
    publishable_recommendations,
    refresh_staleness,
)
from dmvma_intel.report import build_blocks, render_html, render_markdown
from dmvma_intel.research import (
    UNLIMITED,
    Freshness,
    ResearchRunner,
    Target,
    TargetError,
    UsageRecorder,
    finish_run,
    load_run,
    reassess_stored_pages,
    resolve_targets,
    spent_for_run,
    start_run,
    summarize,
    target_for,
    utcnow,
)
from dmvma_intel.retry import RetryPolicy
from dmvma_intel.semantic import EmbedReport, MissingReference, embed_orgs, hybrid_rank

DATA_DIR = REPO_ROOT / "data"
REPORTS = PRIVATE_DIR / "reports"
LABELS = PRIVATE_DIR / "eval" / "ranking_labels.csv"
REFERENCE_NAME = "DMV Music Alliance"


def find_workbook(explicit: Path | None) -> Path:
    if explicit:
        return explicit
    found = sorted(DATA_DIR.glob("*.xlsx"))
    if len(found) != 1:
        raise SystemExit(f"Expected exactly one .xlsx in {DATA_DIR}, found {len(found)}; "
                         "pass --workbook")
    return found[0]


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")


# --- ingest --------------------------------------------------------------------------------------


def cmd_ingest(args: argparse.Namespace) -> None:
    cfg = load_ranking_config()
    workbook = find_workbook(args.workbook)
    raw = read_workbook(workbook)
    records, report = build_records(raw, cfg.gazetteer())
    try:
        profile = load_profile()
        ref_name, ref_site = profile.organization, profile.public_website
    except ProfileMissing:
        ref_name, ref_site = REFERENCE_NAME, None
    with session_scope(make_engine()) as session:
        counts = upsert_organizations(session, records)
        ensure_reference_org(session, ref_name, ref_site)
        corrections = load_corrections()
        if corrections:  # a re-ingest must never silently revert owner-verified corrections
            apply_corrections(session, corrections, utcnow())
    _write_json(REPORTS / "ingest_report.json", report.to_dict() | {"db": counts})
    print(f"Workbook sha256 {raw.sha256[:16]}… (unchanged after read)")
    print(f"Inventory rows {report.inventory_rows} → organizations {report.organizations} "
          f"(inserted {counts['inserted']}, updated {counts['updated']})")
    print(f"Evidence rows {report.evidence_rows} → linked {report.evidence_linked}, "
          f"unmatched {len(report.evidence_unmatched)}")
    print(f"Report: {REPORTS / 'ingest_report.json'}")


# --- rank ----------------------------------------------------------------------------------------


def _criterion_cells(a: Assessment) -> dict[str, object]:
    return {c: a.criteria[c].score for c in CRITERIA}


def cmd_rank(args: argparse.Namespace) -> None:
    cfg = load_ranking_config()
    profile = load_profile()
    with session_scope(make_engine()) as session:
        results = rank_organizations(session, cfg, profile.reference_text)
        prior = {o.normalized_name: o.inventory_category for o in
                 session.scalars(select(Organization)).all()}
    ordered = sorted(results, key=lambda a: (-a.ranking_score, a.name))
    shortlist, needs_url = build_shortlist(ordered, cfg)
    pilot = select_pilot(shortlist, cfg)
    with session_scope(make_engine()) as session:  # research run A targets this shortlist
        session.execute(update(Organization).values(is_shortlisted=False))
        session.execute(update(Organization)
                        .where(Organization.normalized_name.in_([a.key for a in shortlist]))
                        .values(is_shortlisted=True))

    REPORTS.mkdir(parents=True, exist_ok=True)
    with (REPORTS / "ranking.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["rank", "organization", "tier", "ranking_score", "raw_score", "coverage",
                         "keyword_score", *CRITERIA, "capability_areas", "tier_reason",
                         "website", "prior_category_not_scored"])
        for i, a in enumerate(ordered, 1):
            writer.writerow([i, a.name, a.tier or "unclassified", f"{a.ranking_score:.3f}",
                             "" if a.raw_score is None else f"{a.raw_score:.3f}",
                             f"{a.coverage:.2f}", a.keyword_score,
                             *_criterion_cells(a).values(), ";".join(a.capability_areas),
                             a.tier_reason, a.website or "", prior.get(a.key) or ""])
    with (REPORTS / "shortlist.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["organization", "tier", "ranking_score", "coverage", "website",
                         "pilot_candidate"])
        for a in shortlist:
            writer.writerow([a.name, a.tier, f"{a.ranking_score:.3f}", f"{a.coverage:.2f}",
                             a.website, a in pilot])

    # Agreement with the prior (unscored) inventory categories: a sanity check, not accuracy.
    crosstab: dict[str, Counter[str]] = defaultdict(Counter)
    for a in results:
        crosstab[prior.get(a.key) or "unknown"][a.tier or "unclassified"] += 1
    by_name = {a.key: (i, a) for i, a in enumerate(ordered, 1)}
    provisional = []
    for name in profile.provisional_pilot_candidates:
        hit = by_name.get(normalize_name(name))
        provisional.append({"name": name, "rank": hit[0] if hit else None,
                            "tier": hit[1].tier if hit else None,
                            "score": round(hit[1].ranking_score, 3) if hit else None,
                            "in_shortlist": bool(hit) and hit[1] in shortlist})
    _write_json(REPORTS / "ranking_summary.json", {
        "version": cfg.version,
        "tier_counts": Counter(a.tier or "unclassified" for a in results),
        "shortlist": [a.name for a in shortlist],
        "needs_url": [a.name for a in needs_url],
        "pilot": [{"name": a.name, "tier": a.tier, "score": round(a.ranking_score, 3)}
                  for a in pilot],
        "provisional_candidates": provisional,
        "tier_vs_prior_category": {k: dict(v) for k, v in crosstab.items()},
        "top": [{"rank": i, **{"name": a.name, "tier": a.tier,
                               "explanation": a.explanation(cfg.version)}}
                for i, a in enumerate(ordered[: args.top], 1)],
    })
    print(f"Ranked {len(results)} organizations; tiers: "
          f"{dict(Counter(a.tier or 'unclassified' for a in results))}")
    print(f"Shortlist {len(shortlist)}; pilot: {[a.name for a in pilot]}")
    print(f"Reports in {REPORTS}")


# --- evaluation ----------------------------------------------------------------------------------


def _ranked_from_db() -> list[Organization]:
    with session_scope(make_engine()) as session:
        return list(session.scalars(
            select(Organization).where(Organization.is_reference.is_(False),
                                       Organization.relevance_score.is_not(None))
            .order_by(Organization.relevance_score.desc())).all())


def cmd_eval_template(args: argparse.Namespace) -> None:
    if LABELS.exists() and not args.force:
        raise SystemExit(f"{LABELS} exists; use --force to overwrite (labels would be lost)")
    orgs = _ranked_from_db()
    if not orgs:
        raise SystemExit("No ranked organizations: run `ingest` and `rank` first")
    orgs = [o for o in orgs if not needs_dmvma_clarification(o.data_conflicts)]
    by_tier: dict[str | None, list[str]] = defaultdict(list)
    for o in orgs:
        by_tier[o.tier].append(o.normalized_name)
    try:
        must = [normalize_name(n) for n in load_profile().provisional_pilot_candidates]
    except ProfileMissing:
        must = []
    known = {o.normalized_name for o in orgs}
    per_tier = {"core_peer": 3, "strategic_benchmark": 3, "capability_analog": 2,
                "potential_partner": 2, "commercial_platform": 1, "low_relevance": 1, None: 1}
    keys = stratified_sample(by_tier, per_tier, [m for m in must if m in known])
    lookup = {o.normalized_name: o for o in orgs}
    write_label_template(LABELS, [
        {"normalized_name": k, "organization": lookup[k].canonical_name,
         "website": lookup[k].website_url or ""} for k in keys])
    print(f"Wrote {len(keys)} blind rows to {LABELS} (no scores/tiers shown, shuffled)")


def cmd_eval_ranking(args: argparse.Namespace) -> None:
    labels = load_labels(args.labels)
    if not labels:
        raise SystemExit(f"No filled-in labels in {args.labels}")
    orgs = _ranked_from_db()
    rule = {o.normalized_name: o.relevance_score or 0.0 for o in orgs}
    keyword = {o.normalized_name: (o.relevance_explanation or {}).get("keyword_baseline") or 0.0
               for o in orgs}
    tiers = {o.normalized_name: o.tier for o in orgs}
    report = evaluate(labels, {"keyword_baseline": keyword, "rules": rule}, tiers)
    _write_json(REPORTS / "ranking_eval.json", report)
    print(json.dumps(report, indent=2))


# --- research (Phase 3) ------------------------------------------------------------------------


def _caps(preset: RunPreset, app: AppConfig, args: argparse.Namespace) -> Meters:
    """Per-run caps: the preset's, optionally overridden, never above settings.toml ceilings."""
    b = app.budget
    caps = {
        FIRECRAWL_CREDITS: preset.max_firecrawl_credits if args.max_credits is None
        else args.max_credits,
        OPENAI_USD: preset.max_openai_usd if args.max_usd is None else args.max_usd,
        OPENAI_CALLS: float(preset.max_openai_calls),
    }
    ceilings = {FIRECRAWL_CREDITS: b.max_firecrawl_credits_per_run,
                OPENAI_USD: b.max_openai_usd_per_run,
                OPENAI_CALLS: float(b.max_openai_calls_per_run)}
    for meter, cap in caps.items():
        if cap > ceilings[meter]:
            raise SystemExit(f"{meter} cap {cap} exceeds the settings.toml ceiling "
                             f"{ceilings[meter]}")
    return caps


def _targets_by_id(session: Session, ids: list[int]) -> list[Target]:
    orgs = {o.id: o for o in session.scalars(select(Organization)
                                            .where(Organization.id.in_(ids)))}
    bad = [i for i in ids if i not in orgs or needs_dmvma_clarification(orgs[i].data_conflicts)]
    if bad:
        raise SystemExit(f"Run targets missing or excluded: {bad}")
    return [target_for(orgs[i]) for i in ids]


def _print_plan(preset_name: str, preset: RunPreset, targets: list[Target], planned: Meters,
                caps: Meters, margin: float, problems: list[str], summary: dict) -> None:
    print(f"Preset {preset_name}: {preset.description}")
    print(f"Targets: {len(targets)} organizations "
          f"({sum(t.is_reference for t in targets)} reference)")
    print("Planned usage (worst case where pages are not cached yet):")
    for meter in (FIRECRAWL_CREDITS, OPENAI_USD, OPENAI_CALLS):
        amount = planned.get(meter, 0.0)
        with_margin = amount * (1 + margin) if meter != OPENAI_CALLS else amount
        print(f"  {meter:18} plan {amount:10.4f}  with {margin:.0%} margin {with_margin:10.4f}"
              f"  cap {caps[meter]:10.4f}")
    print(f"Maps: {summary['maps']}  pages: {summary['pages']}  "
          f"cache-hit rate: {summary['cache_hit_rate']}")
    print("FITS within caps (incl. margin)" if not problems else
          "DOES NOT FIT: " + "; ".join(problems))


def _write_report(name: str, payload: object) -> Path:
    path = REPORTS / name
    _write_json(path, payload)
    return path


@dataclass
class LivePlan:
    preset: RunPreset
    targets: list[Target]
    caps: Meters
    config: dict[str, Any]
    policy: RetryPolicy
    freshness: Freshness
    refresh: bool
    resumed: ResearchRun | None


def cmd_research(args: argparse.Namespace) -> None:
    settings, app, rcfg = get_settings(), get_app_config(), load_research_config()
    engine = make_engine()
    resumed: ResearchRun | None = None
    if args.resume is not None:
        if not args.live:
            raise SystemExit("--resume continues a live run; add --live (dry runs are not resumed)")
        resumed = load_run(engine, args.resume)
        preset_name = resumed.config["preset"]
        refresh = bool(resumed.config.get("refresh"))
    else:
        if not args.preset:
            raise SystemExit("--preset is required (A or B)")
        preset_name, refresh = args.preset, args.refresh
    preset = rcfg.runs[preset_name]
    if preset.pages_per_org > app.budget.max_pages_per_org:
        raise SystemExit("preset pages_per_org exceeds settings.toml max_pages_per_org")
    profile = load_profile()
    caps = _caps(preset, app, args) if resumed is None else {
        k: (UNLIMITED if v is None else float(v)) for k, v in resumed.caps.items()}
    max_orgs = (app.budget.max_orgs_per_validation_run if preset.kind == "shortlist_validation"
                else app.budget.max_orgs_per_run)
    pilot = list(profile.provisional_pilot_candidates)
    if args.swap:
        if not profile.pilot_first_alternate:
            raise SystemExit("No pilot alternate configured in the profile")
        pilot = [profile.pilot_first_alternate if normalize_name(n) == normalize_name(args.swap)
                 else n for n in pilot]
    with session_scope(engine) as session:
        try:
            targets = (_targets_by_id(session, resumed.config["org_ids"]) if resumed else
                       resolve_targets(session, preset, pilot_names=pilot,
                                       names=args.org or (), max_orgs=max_orgs))
        except TargetError as exc:
            raise SystemExit(str(exc)) from exc
    policy = RetryPolicy(max_retries=app.budget.max_retries,
                         backoff_base_seconds=app.http.backoff_base_seconds)
    freshness = Freshness.for_run(rcfg, utcnow(), refresh=refresh,
                                  run_started=resumed.started_at if resumed else None)

    # 1) Plan: the same code path in dry-run mode. No network, no database writes.
    plan_guard = BudgetGuard(caps={m: UNLIMITED for m in caps}, dry_run=True)
    planner = ResearchRunner(engine, None, plan_guard, policy, rcfg, app, run_id=None,
                             pages_per_org=preset.pages_per_org, freshness=freshness,
                             refresh=refresh, max_workers=1)
    outcomes = planner.run(targets)
    embed_plan: EmbedReport | None = None
    if preset.embeddings:
        unscraped = sum(any(p.status == "planned" for p in o.pages) for o in outcomes)
        embed_plan = embed_orgs(engine, None, plan_guard, policy, settings, app, rcfg.embedding,
                                _semantic_scope(engine, targets), unscraped_orgs=unscraped)
    planned = {m: plan_guard.spent(m) for m in caps}
    problems = plan_shortfalls(planned, caps, app.budget.safety_margin)
    plan_summary = summarize(engine, None, outcomes, plan_guard)
    _print_plan(preset_name, preset, targets, planned, caps, app.budget.safety_margin, problems,
                plan_summary)
    config = {"preset": preset_name, "org_ids": [t.org_id for t in targets],
              "pages_per_org": preset.pages_per_org, "refresh": refresh,
              "research_version": rcfg.version, "embedding_model": app.models.embedding,
              "prep_version": rcfg.embedding.prep_version, "hybrid_version": rcfg.hybrid.version,
              "safety_margin": app.budget.safety_margin}

    if not args.live:
        run_id = start_run(engine, kind=preset.kind, dry_run=True, config=config, caps=caps)
        recorder = UsageRecorder(engine, run_id)
        for event in plan_guard.events:
            recorder(event)
        counts = plan_summary | {"plan": planned, "fits": not problems, "problems": problems,
                                 "embedding": embed_plan.as_dict() if embed_plan else None}
        counts["run_id"] = run_id
        finish_run(engine, run_id, "succeeded", counts)
        path = _write_report(f"research_run_{run_id}_dry.json", counts)
        print(f"DRY RUN only - no external request was made. Plan saved as run {run_id}: {path}")
        return

    # 2) Live run gates.
    if problems:
        raise SystemExit("Refusing the live run: the plan does not fit the caps with the "
                         "safety margin. Reduce scope or get approval for higher caps.")
    if not profile.approved:
        raise SystemExit("Refusing the live run: the DMVMA profile is not approved "
                         "(private/dmvma_profile.toml approved = false)")
    if settings.firecrawl_api_key is None:
        raise SystemExit("FIRECRAWL_API_KEY is not set")
    if preset.embeddings and settings.openai_api_key is None:
        raise SystemExit("OPENAI_API_KEY is not set")
    _run_live(engine, LivePlan(preset, targets, caps, config, policy, freshness, refresh,
                               resumed))


def _semantic_scope(engine: Engine, targets: list[Target]) -> list[int]:
    """Embeddings and hybrid ranking always cover the whole shortlist + DMVMA (plus any
    other targets): unchanged text is a free cache hit, so a targeted run still refreshes
    every comparison against a corrected reference without re-embedding valid content."""
    with session_scope(engine) as session:
        ids = list(session.scalars(select(Organization.id).where(
            (Organization.is_shortlisted.is_(True)) | (Organization.is_reference.is_(True))
            | (Organization.validation["benchmark_role"].astext == "supplementary"))
            .order_by(Organization.id)))
    return ids + [t.org_id for t in targets if t.org_id not in ids]


def _run_live(engine: Engine, plan: LivePlan) -> None:
    from dmvma_intel.firecrawl_client import FirecrawlClient
    from dmvma_intel.openai_client import OpenAIClient
    from dmvma_intel.robots import RobotsPolicy, http_fetcher

    settings, app, rcfg = get_settings(), get_app_config(), load_research_config()
    preset, targets = plan.preset, plan.targets
    run_id = plan.resumed.id if plan.resumed else start_run(
        engine, kind=preset.kind, dry_run=False, config=plan.config, caps=plan.caps)
    guard = BudgetGuard(caps=plan.caps, safety_margin=app.budget.safety_margin,
                        on_usage=UsageRecorder(engine, run_id))
    if plan.resumed:
        guard.preload(spent_for_run(engine, run_id))
    assert settings.firecrawl_api_key is not None
    firecrawl = FirecrawlClient(settings.firecrawl_api_key, rcfg.firecrawl,
                                timeout_seconds=app.http.timeout_seconds,
                                max_concurrency=app.http.max_concurrency)
    robots = RobotsPolicy(http_fetcher(rcfg.robots.user_agent, app.http.timeout_seconds),
                          rcfg.robots.agents, rcfg.robots.max_crawl_delay_seconds)
    openai: OpenAIClient | None = None
    status, error = "succeeded", None
    outcomes: list = []
    embed_report: EmbedReport | None = None
    hybrid: list | None = None
    try:
        runner = ResearchRunner(engine, firecrawl, guard, plan.policy, rcfg, app, run_id=run_id,
                                pages_per_org=preset.pages_per_org, freshness=plan.freshness,
                                refresh=plan.refresh, robots=robots,
                                max_workers=app.http.max_concurrency)
        outcomes = runner.run(targets)
        if runner.stop_reason:
            status = "stopped_budget" if runner.stop_reason.startswith("budget") else "failed"
            error = runner.stop_reason
        if preset.embeddings and not runner.stop_reason:
            assert settings.openai_api_key is not None
            openai = OpenAIClient(settings.openai_api_key, timeout_seconds=app.http.timeout_seconds,
                                  max_concurrency=app.http.max_concurrency)
            scope = _semantic_scope(engine, targets)
            embed_report = embed_orgs(engine, openai, guard, plan.policy, settings, app,
                                      rcfg.embedding, scope, run_id=run_id)
            try:
                hybrid = hybrid_rank(engine, load_ranking_config(), rcfg.hybrid,
                                     app.models.embedding, scope, rcfg.embedding,
                                     app.models.max_input_chars_per_page)
            except MissingReference as exc:
                error = str(exc)
        if status == "succeeded" and any(o.status != "ok" for o in outcomes):
            status = "partial"
    except BudgetExceeded as exc:
        status, error = "stopped_budget", str(exc)
    except KeyboardInterrupt:
        finish_run(engine, run_id, "failed", {"interrupted": True},
                   f"interrupted; continue with: research --resume {run_id} --live")
        raise
    finally:
        firecrawl.close()
        if openai is not None:
            openai.close()
    counts = summarize(engine, run_id, outcomes, guard) | {
        "embedding": embed_report.as_dict() if embed_report else None,
        "hybrid_top": hybrid[:10] if hybrid else None}
    finish_run(engine, run_id, status, counts, error)
    path = _write_report(f"research_run_{run_id}.json", counts)
    print(json.dumps({k: counts[k] for k in ("orgs", "pages", "spent", "cache_hit_rate")},
                     indent=2))
    print(f"Run {run_id} {status}. Report: {path}")
    if status in ("failed", "stopped_budget", "partial"):
        print(f"Unfinished work can be continued with: research --resume {run_id} --live")


def cmd_rank_hybrid(args: argparse.Namespace) -> None:
    app, rcfg = get_app_config(), load_research_config()
    engine = make_engine()
    with session_scope(engine) as session:
        ids = list(session.scalars(select(Organization.id).where(
            Organization.is_shortlisted.is_(True), Organization.is_reference.is_(False))))
    try:
        results = hybrid_rank(engine, load_ranking_config(), rcfg.hybrid, app.models.embedding,
                              ids, rcfg.embedding, app.models.max_input_chars_per_page)
    except MissingReference as exc:
        raise SystemExit(str(exc)) from exc
    path = _write_report("hybrid_ranking.json", {"version": rcfg.hybrid.version,
                                                  "provisional": True, "results": results})
    hybrid = [r for r in results if r["method"] == "hybrid"]
    rule_only = [r for r in results if r["method"] != "hybrid"]
    print(f"HYBRID ({len(hybrid)} orgs with comparable semantic evidence; "
          "score = rules-v2 + provisional semantic criterion)")
    for i, r in enumerate(hybrid[: args.top], 1):
        print(f"{i:3} {r['score']:.3f} (rules {r['rule_score']:.3f}) "
              f"cos {r['semantic_cosine']:.3f} cov {r['research_coverage']:.1f} "
              f"{r['tier'] or 'unclassified':20} {r['name']}")
    print(f"RULE-ONLY ({len(rule_only)} orgs; no comparable semantic evidence; NOT ranked "
          "against the hybrid list)")
    for r in rule_only:
        rule = "n/a" if r["rule_score"] is None else f"{r['rule_score']:.3f}"
        print(f"      rules {rule}  cos  NULL  cov {r['research_coverage']:.1f} "
              f"{r['tier'] or 'unclassified':20} {r['name']}  [{', '.join(r['flags'])}]")
    if results and results[0].get("thresholds_saturated"):
        print("WARNING: semantic thresholds are SATURATED - every hybrid org gets the same "
              "semantic score, so the hybrid order adds no discrimination over rules-v2. "
              "Raw cosines are preserved; thresholds stay provisional (no tuning without labels).")
    print("Operational ranking: rules-v2 (primary until independent evaluation).")
    print(f"PROVISIONAL ({rcfg.hybrid.version}); report: {path}")


def cmd_apply_corrections(args: argparse.Namespace) -> None:
    corrections = load_corrections(args.path)
    if corrections is None:
        raise SystemExit(f"No corrections file at {args.path}")
    with session_scope(make_engine()) as session:
        try:
            report = apply_corrections(session, corrections, utcnow())
        except CorrectionError as exc:
            raise SystemExit(str(exc)) from exc
        reassessed = reassess_stored_pages(session, load_research_config())
    for row in report:
        print(f"{row['org']}: {', '.join(row['changed']) or 'no change'}")
    print(f"Re-assessed stored pages with current detection rules: {reassessed} changed")


# --- Phase 4: extraction, assessment, review -----------------------------------------------------


def _pilot_org_ids(engine: Engine, names: list[str] | None) -> list[int]:
    wanted = names or list(load_profile().provisional_pilot_candidates)
    keys = [normalize_name(n) for n in wanted]
    with session_scope(engine) as session:
        found = dict(session.execute(select(Organization.normalized_name, Organization.id)
                                     .where(Organization.normalized_name.in_(keys))).all())
    missing = [n for n, k in zip(wanted, keys, strict=True) if k not in found]
    if missing:
        raise SystemExit(f"Organizations not found: {missing}")
    return [found[k] for k in keys]


def _llm_caps(preset_name: str, args: argparse.Namespace) -> Meters:
    from dmvma_intel.config import load_extraction_config

    app, preset = get_app_config(), load_extraction_config().runs[preset_name]
    caps = {FIRECRAWL_CREDITS: 0.0,
            OPENAI_USD: preset.max_openai_usd if args.max_usd is None else args.max_usd,
            OPENAI_CALLS: float(preset.max_openai_calls)}
    if caps[OPENAI_USD] > app.budget.max_openai_usd_per_run or (
            caps[OPENAI_CALLS] > app.budget.max_openai_calls_per_run):
        raise SystemExit("caps exceed the settings.toml per-run ceilings")
    return caps


def _llm_command(args: argparse.Namespace, kind: str, preset_name: str) -> None:
    """Shared dry-run / live flow for `extract` (kind=extraction) and `assess`."""
    from dmvma_intel.config import load_extraction_config
    from dmvma_intel.extraction import Extractor, eligible_sources, forbidden_snippets
    from dmvma_intel.verification import Assessor

    settings, app, xcfg = get_settings(), get_app_config(), load_extraction_config()
    engine = make_engine()
    profile = load_profile()
    forbidden = forbidden_snippets(profile)
    caps = _llm_caps(preset_name, args)
    policy = RetryPolicy(max_retries=app.budget.max_retries,
                         backoff_base_seconds=app.http.backoff_base_seconds)
    resumed = load_run(engine, args.resume) if getattr(args, "resume", None) else None
    if resumed is not None and not args.live:
        raise SystemExit("--resume continues a live run; add --live")
    org_ids = (resumed.config["org_ids"] if resumed else
               _pilot_org_ids(engine, getattr(args, "org", None)))

    def build(guard: BudgetGuard, client: object, run_id: int | None) -> object:
        if kind == "extraction":
            skipped: list[str] = []
            with session_scope(engine) as session:
                sources = eligible_sources(session, org_ids,
                                           xcfg.extraction.exclude_page_terms, skipped)
            if skipped:
                print(f"  skipped {len(skipped)} staff/biography page(s) (personal-data "
                      f"minimisation): {skipped}")
            worker = Extractor(engine, client, guard, policy, settings, app, xcfg,
                               run_id=run_id, forbidden=forbidden,
                               retry_failed=getattr(args, "retry_failed", False),
                               max_workers=app.http.max_concurrency)
            return lambda: worker.run(sources)
        worker = Assessor(engine, client, guard, policy, settings, app, xcfg, run_id=run_id,
                          forbidden=forbidden)
        return worker.run

    # 1) Plan with the same code path (no network, no writes).
    plan_guard = BudgetGuard(caps={m: UNLIMITED for m in caps}, dry_run=True)
    plan = build(plan_guard, None, None)()  # type: ignore[operator]
    planned = {m: plan_guard.spent(m) for m in caps}
    problems = plan_shortfalls(planned, caps, app.budget.safety_margin)
    model = app.models.extraction if kind == "extraction" else app.models.judge
    print(f"{kind}: model {model}; {json.dumps(plan.as_dict(), default=str)}")
    print(f"  planned worst case: ${planned[OPENAI_USD]:.4f} "
          f"(with {app.budget.safety_margin:.0%} margin "
          f"${planned[OPENAI_USD] * (1 + app.budget.safety_margin):.4f}), "
          f"{planned[OPENAI_CALLS]:.0f} calls; cap ${caps[OPENAI_USD]:.2f}, "
          f"{caps[OPENAI_CALLS]:.0f} calls")
    print("  FITS within caps (incl. margin)" if not problems else
          "  DOES NOT FIT: " + "; ".join(problems))
    config = {"preset": preset_name, "org_ids": org_ids, "model": model,
              "phase4_config": xcfg.version,
              "prompt_version": (xcfg.extraction.prompt_version if kind == "extraction"
                                 else xcfg.verification.prompt_version)}
    if not args.live:
        run_id = start_run(engine, kind=kind, dry_run=True, config=config, caps=caps)
        recorder = UsageRecorder(engine, run_id)
        for event in plan_guard.events:
            recorder(event)
        counts = {"plan": planned, "fits": not problems, "problems": problems,
                  "report": plan.as_dict()}
        finish_run(engine, run_id, "succeeded", counts)
        path = _write_report(f"{kind}_run_{run_id}_dry.json", counts)
        print(f"DRY RUN only - no external request was made. Plan saved as run {run_id}: {path}")
        return

    if problems:
        raise SystemExit("Refusing the live run: the plan does not fit the caps with the margin")
    if not profile.approved:
        raise SystemExit("Refusing the live run: the DMVMA profile is not approved")
    if settings.openai_api_key is None:
        raise SystemExit("OPENAI_API_KEY is not set")
    from dmvma_intel.openai_client import OpenAIClient

    run_id = resumed.id if resumed else start_run(engine, kind=kind, dry_run=False,
                                                  config=config, caps=caps)
    guard = BudgetGuard(caps=caps, safety_margin=app.budget.safety_margin,
                        on_usage=UsageRecorder(engine, run_id))
    if resumed:
        guard.preload(spent_for_run(engine, run_id))
    client = OpenAIClient(settings.openai_api_key, timeout_seconds=max(
        app.http.timeout_seconds, 120), max_concurrency=app.http.max_concurrency)
    try:
        report = build(guard, client, run_id)()  # type: ignore[operator]
    except KeyboardInterrupt:
        finish_run(engine, run_id, "failed", {"interrupted": True},
                   f"interrupted; continue with: {kind} --resume {run_id} --live")
        raise
    finally:
        client.close()
    stop = report.stop_reason
    status = ("stopped_budget" if stop and stop.startswith("budget") else
              "failed" if stop else "succeeded")
    counts = {"report": report.as_dict(),
              "spent": {m: round(guard.spent(m), 6) for m in (OPENAI_USD, OPENAI_CALLS)}}
    finish_run(engine, run_id, status, counts, stop)
    path = _write_report(f"{kind}_run_{run_id}.json", counts)
    print(json.dumps(counts["spent"]), f"Run {run_id} {status}. Report: {path}")


def cmd_extract(args: argparse.Namespace) -> None:
    _llm_command(args, "extraction", "extract_pilot")


def cmd_assess(args: argparse.Namespace) -> None:
    _llm_command(args, "verification", "assess_pilot")


REVIEW_DIR = PRIVATE_DIR / "review"


def cmd_consolidate(args: argparse.Namespace) -> None:
    from dmvma_intel.consolidation import consolidate
    from dmvma_intel.extraction import refresh_evidence_states

    with session_scope(make_engine()) as session:
        refresh_evidence_states(session)
        counts = consolidate(session)
    print(json.dumps(counts))


def cmd_review_export(args: argparse.Namespace) -> None:
    from dmvma_intel.consolidation import consolidate
    from dmvma_intel.extraction import refresh_evidence_states
    from dmvma_intel.review import export_review_csv

    path = args.path or REVIEW_DIR / f"findings_review_{utcnow():%Y%m%dT%H%M%SZ}.csv"
    with session_scope(make_engine()) as session:
        refresh_evidence_states(session)
        consolidate(session)
        n = export_review_csv(session, path)
    print(f"Exported {n} findings for human review: {path} (CONFIDENTIAL; never commit)")


def cmd_review_import(args: argparse.Namespace) -> None:
    from dmvma_intel.review import import_review_csv

    with session_scope(make_engine()) as session:
        report = import_review_csv(session, args.path, utcnow())
        if not report.ok:
            session.rollback()
            print("\n".join(report.errors))
            raise SystemExit(f"Rejected: {len(report.errors)} invalid row(s); nothing applied")
    print(f"Applied {report.applied}, unchanged {report.unchanged}, blank {report.blank}")


def cmd_findings_summary(args: argparse.Namespace) -> None:
    from dmvma_intel.extraction import dumps, findings_summary, refresh_evidence_states

    with session_scope(make_engine()) as session:
        refresh_evidence_states(session)
        print(dumps(findings_summary(session)))


# --- Phase 5: benchmark + recommendations (offline; no external calls) ---------------------------


@dataclass
class Phase5:
    cfg: BenchmarkConfig
    playbook: Playbook
    profile: DmvmaProfile
    evidence: EvidenceSet
    bench: Benchmark


def _phase5(session: Session) -> Phase5:
    refresh_evidence_states(session)
    cfg, playbook, profile = load_benchmark_config(), load_playbook(), load_profile()
    evidence = collect_evidence(session, cfg)
    bench = build_benchmark(session, evidence, profile, playbook.profile_mapping, cfg)
    return Phase5(cfg, playbook, profile, evidence, bench)


def _print_evidence(evidence: EvidenceSet) -> None:
    units = len({i.unit for i in evidence.items})
    print(f"Evidence: {len(evidence.items)} eligible approved findings = {units} independent "
          f"facts; excluded {len(evidence.excluded)}")
    for fid, reason in sorted(evidence.excluded.items()):
        print(f"  excluded #{fid}: {reason}")


def cmd_benchmark(args: argparse.Namespace) -> None:
    with session_scope(make_engine()) as session:
        ctx = _phase5(session)
        counts = save_benchmark(session, ctx.bench, utcnow())
    _print_evidence(ctx.evidence)
    print(f"Capability assessments ({ctx.cfg.version}): {json.dumps(counts)}")
    for area in ctx.bench.areas:
        print(f"  {'sufficient  ' if area.sufficient else 'insufficient'} {area.label}: "
              f"{area.reason}")


def cmd_recommend(args: argparse.Namespace) -> None:
    engine = make_engine()
    run_id = start_run(engine, kind="recommendation", dry_run=False, config={}, caps={})
    try:
        with session_scope(engine) as session:
            ctx = _phase5(session)
            saved = save_benchmark(session, ctx.bench, utcnow())
            report = generate(session, ctx.playbook, ctx.profile, ctx.evidence, ctx.bench,
                              ctx.cfg, utcnow(), run_id)
            run = session.get(ResearchRun, run_id)
            run.config = {"method": ctx.cfg.version, "playbook": ctx.playbook.version,
                          "profile": ctx.profile.version, "external_calls": 0}
            rows = [(r.priority, r.confidence, r.evidence_state, r.review_status, r.action,
                     r.title) for r in current_recommendations(session)]
    except Exception as exc:
        finish_run(engine, run_id, "failed", {}, type(exc).__name__)
        if isinstance(exc, (PlaybookError, MappingError)):
            raise SystemExit(f"Nothing generated: {exc}") from exc
        raise
    finish_run(engine, run_id, "partial" if report.blocked else "succeeded",
               {"benchmark": saved, "recommendations": report.as_dict()})
    _print_evidence(ctx.evidence)
    print(json.dumps(report.as_dict(), indent=2))
    for priority, confidence, state, status, action, title in rows:
        print(f"  [{priority:<6} | confidence {confidence:<6} | {state} | {status}] "
              f"{action}: {title}")
    print(f"Run {run_id}. No external request was made. Nothing is final until a human "
          "approves it.")


def cmd_recommend_review_export(args: argparse.Namespace) -> None:
    path = args.path or REVIEW_DIR / f"recommendations_review_{utcnow():%Y%m%dT%H%M%SZ}.csv"
    with session_scope(make_engine()) as session:
        refresh_staleness(session, _phase5(session).evidence)
        n = export_recommendation_reviews(session, path)
    print(f"Exported {n} recommendations for human review: {path} (CONFIDENTIAL; never commit)")


def cmd_recommend_review_import(args: argparse.Namespace) -> None:
    with session_scope(make_engine()) as session:
        evidence = _phase5(session).evidence
        report = import_recommendation_reviews(session, args.path, evidence, utcnow())
        if not report.ok:
            session.rollback()
            print("\n".join(report.errors))
            raise SystemExit(f"Rejected: {len(report.errors)} invalid row(s); nothing applied")
        ready = len(publishable_recommendations(session, evidence))
    print(f"Applied {report.applied}, unchanged {report.unchanged}, blank {report.blank}; "
          f"{ready} recommendation(s) publishable")


def cmd_strategy_report(args: argparse.Namespace) -> None:
    name = "strategy_final" if args.final else "strategy_preview"
    with session_scope(make_engine()) as session:
        ctx = _phase5(session)
        refresh_staleness(session, ctx.evidence)
        try:
            blocks = build_blocks(session, ctx.bench, ctx.evidence, ctx.playbook, ctx.cfg,
                                  utcnow(), final=args.final)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
    folder = REPORTS / "phase5"
    folder.mkdir(parents=True, exist_ok=True)
    for suffix, text in (("md", render_markdown(blocks)), ("html", render_html(blocks))):
        (folder / f"{name}.{suffix}").write_bytes(text.encode("utf-8"))
        print(f"{folder / name}.{suffix} (CONFIDENTIAL; never commit)")


def cmd_run_summary(args: argparse.Namespace) -> None:
    with session_scope(make_engine()) as session:
        run = session.get(ResearchRun, args.run_id)
        if run is None:
            raise SystemExit(f"Run {args.run_id} not found")
        print(json.dumps({"id": run.id, "kind": run.kind, "status": run.status,
                          "dry_run": run.dry_run, "started_at": run.started_at,
                          "finished_at": run.finished_at, "caps": run.caps, "error": run.error,
                          "counts": {k: v for k, v in (run.counts or {}).items()
                                     if k != "per_org"}}, indent=2, default=str))


def main(argv: list[str] | None = None) -> None:
    # Windows consoles default to cp1252; org names and reports contain Unicode.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    parser = argparse.ArgumentParser(prog="dmvma-intel")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("ingest", help="load the inventory workbook into Postgres")
    p.add_argument("--workbook", type=Path)
    p.set_defaults(func=cmd_ingest)
    p = sub.add_parser("rank", help="score, tier and shortlist organizations")
    p.add_argument("--top", type=int, default=20)
    p.set_defaults(func=cmd_rank)
    p = sub.add_parser("eval-template", help="write a blind labelling sheet")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_eval_template)
    p = sub.add_parser("eval-ranking", help="compare ranking methods against labels")
    p.add_argument("--labels", type=Path, default=LABELS)
    p.set_defaults(func=cmd_eval_ranking)
    p = sub.add_parser("research", help="web research (dry run unless --live)")
    p.add_argument("--preset", choices=sorted(load_research_config().runs))
    p.add_argument("--live", action="store_true",
                   help="make billable Firecrawl/OpenAI requests (needs owner approval)")
    p.add_argument("--refresh", action="store_true", help="ignore cached maps and pages")
    p.add_argument("--resume", type=int, metavar="RUN_ID")
    p.add_argument("--org", action="append", metavar="NAME",
                   help="organization for list presets (repeatable)")
    p.add_argument("--swap", metavar="PILOT_NAME",
                   help="replace this pilot org with the profile's first alternate")
    p.add_argument("--max-credits", type=float)
    p.add_argument("--max-usd", type=float)
    p.set_defaults(func=cmd_research)
    p = sub.add_parser("rank-hybrid", help="Stage-B hybrid ranking from stored embeddings")
    p.add_argument("--top", type=int, default=30)
    p.set_defaults(func=cmd_rank_hybrid)
    for name, func, helptext in (("extract", cmd_extract, "Phase 4 structured extraction"),
                                 ("assess", cmd_assess, "Phase 4 AI evidence assessment")):
        p = sub.add_parser(name, help=f"{helptext} (dry run unless --live)")
        p.add_argument("--live", action="store_true")
        p.add_argument("--max-usd", type=float)
        p.add_argument("--resume", type=int, metavar="RUN_ID")
        if name == "extract":
            p.add_argument("--org", action="append", metavar="NAME")
            p.add_argument("--retry-failed", action="store_true",
                           help="re-run chunks whose cached result was a refusal/truncation")
        p.set_defaults(func=func)
    p = sub.add_parser("consolidate-findings",
                       help="group near-duplicates and flag conflicting metrics (offline)")
    p.set_defaults(func=cmd_consolidate)
    p = sub.add_parser("review-export", help="export findings to a private review CSV")
    p.add_argument("--path", type=Path)
    p.set_defaults(func=cmd_review_export)
    p = sub.add_parser("review-import", help="apply human review decisions from a CSV")
    p.add_argument("path", type=Path)
    p.set_defaults(func=cmd_review_import)
    p = sub.add_parser("findings-summary", help="counts by status and capability area")
    p.set_defaults(func=cmd_findings_summary)
    p = sub.add_parser("benchmark", help="Phase 5 qualitative benchmark (offline)")
    p.set_defaults(func=cmd_benchmark)
    p = sub.add_parser("recommend", help="benchmark, then generate recommendations (offline)")
    p.set_defaults(func=cmd_recommend)
    p = sub.add_parser("recommend-review-export",
                       help="export recommendations to a private review CSV")
    p.add_argument("--path", type=Path)
    p.set_defaults(func=cmd_recommend_review_export)
    p = sub.add_parser("recommend-review-import",
                       help="apply human decisions on recommendations from a CSV")
    p.add_argument("path", type=Path)
    p.set_defaults(func=cmd_recommend_review_import)
    p = sub.add_parser("strategy-report", help="write the private leadership report")
    p.add_argument("--final", action="store_true",
                   help="only approved recommendations with current evidence")
    p.set_defaults(func=cmd_strategy_report)
    p = sub.add_parser("apply-corrections", help="apply owner-verified org corrections")
    p.add_argument("--path", type=Path, default=PRIVATE_DIR / "org_corrections.toml")
    p.set_defaults(func=cmd_apply_corrections)
    p = sub.add_parser("run-summary", help="show a research run's usage and outcomes")
    p.add_argument("run_id", type=int)
    p.set_defaults(func=cmd_run_summary)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
