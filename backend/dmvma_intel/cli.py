"""Command-line entry point for offline pipeline steps.

    python -m dmvma_intel.cli ingest          # workbook -> organizations (idempotent)
    python -m dmvma_intel.cli rank            # rules + keyword baseline -> scores, tiers, shortlist
    python -m dmvma_intel.cli eval-template   # blind 15–20 org labelling sheet (private/)
    python -m dmvma_intel.cli eval-ranking    # metrics once labels are filled in

All outputs containing organizational data are written under the gitignored ``private/``.
No command in Phase 2 calls an external API.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from sqlalchemy import select

from dmvma_intel.config import REPO_ROOT, get_settings
from dmvma_intel.db import make_engine, session_scope
from dmvma_intel.evaluation import evaluate, load_labels, stratified_sample, write_label_template
from dmvma_intel.ingest import (
    build_records,
    ensure_reference_org,
    read_workbook,
    upsert_organizations,
)
from dmvma_intel.log import configure_logging
from dmvma_intel.models import Organization
from dmvma_intel.normalize import normalize_name
from dmvma_intel.profile import PRIVATE_DIR, ProfileMissing, load_profile
from dmvma_intel.ranking import (
    CRITERIA,
    Assessment,
    build_shortlist,
    load_ranking_config,
    needs_dmvma_clarification,
    rank_organizations,
    select_pilot,
)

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
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
