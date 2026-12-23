"""Phase 5 recommendation engine: private playbook + approved evidence -> versioned,
explainable, human-reviewed recommendations. Deterministic; the code makes no LLM or network
call. How the playbook text was drafted is stated in the playbook's own ``authorship_note``.

The wording lives in a confidential playbook (``private/recommendation_playbook.toml``) because
it interprets DMVMA's internal needs. This module does not trust it. Before anything is stored:

- every citation must be an eligible approved finding that shows a declared practice;
- the text may not contain amounts, percentages, effectiveness claims, or the name of an
  organization that is not cited; benefits must be phrased as possibilities;
- each recommendation must answer a need that really exists in the approved DMVMA profile;
- the capability area needs enough evidence, and "adopt" needs more than limited evidence.

Priority, evidence strength and confidence are computed here, never written by the author.
Lifecycle: identical inputs change nothing; changed inputs create a new pending version;
evidence that changes or loses approval marks a recommendation stale; only
``publishable_recommendations()`` may be shown as final.

``review_status`` is a reviewer's judgement of the advice. It is never a leadership decision to
implement it; such decisions are deliberately not stored.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import tomllib
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from dmvma_intel.benchmark import Benchmark, ProfileMapping, plural, stable_hash
from dmvma_intel.config import BenchmarkConfig, ScoringConfig
from dmvma_intel.evidence import MONEY, EvidenceItem, EvidenceSet, unit_weight
from dmvma_intel.models import (
    Organization,
    Recommendation,
    RecommendationFinding,
    RecommendationReview,
)
from dmvma_intel.profile import PRIVATE_DIR, DmvmaProfile
from dmvma_intel.review import DECISIONS, ImportReport, csv_safe, csv_unsafe

DEFAULT_PLAYBOOK_PATH = PRIVATE_DIR / "recommendation_playbook.toml"
GENERATOR = "curated_playbook"
PASSIVE_ACTIONS = ("monitor", "avoid")
LEVEL_ORDER = {"low": 1, "medium": 2, "high": 3}
STRENGTH_RATING = {"limited": 1, "moderate": 2, "strong": 3}
_CITATION = re.compile(r"\[#(\d+)\]")
_PERCENT = re.compile(r"\d\s?%|\bper ?cent\b", re.IGNORECASE)
_HEDGE = re.compile(r"\b(may|might|could)\b", re.IGNORECASE)


class PlaybookError(ValueError):
    """The playbook itself is wrong (wording, mapping, structure): nothing is generated."""


# --- Playbook schema --------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Need(_Strict):
    """Pointer to a documented DMVMA need. ``match`` is the start of a constraint or working
    hypothesis, or the exact name of a capability item (then ``area`` is required)."""

    kind: Literal["constraint", "hypothesis", "capability"]
    match: str = Field(min_length=8)
    area: str | None = None


class Step(_Strict):
    phase: Literal["30", "60", "90"]
    text: str = Field(min_length=1)


class PlaybookEntry(_Strict):
    key: str = Field(pattern=r"^[a-z0-9-]{3,80}$")
    title: str = Field(min_length=1, max_length=300)
    area: str
    action: Literal["adopt", "pilot", "partner", "monitor", "avoid"]
    summary: str = Field(min_length=1)
    practices: list[str] = Field(min_length=1)
    findings: list[int] = Field(min_length=1)
    needs: list[Need] = Field(min_length=1)
    relevance: str = Field(min_length=1)
    overlap: str = Field(min_length=1)
    benefits: list[str] = Field(min_length=1)
    steps: list[Step] = Field(min_length=1)
    timeline: str = Field(min_length=1)
    feasibility: int = Field(ge=1, le=3)
    feasibility_reason: str = Field(min_length=1)
    effort: Literal["low", "medium", "high"]
    resources: str = Field(min_length=1)
    risks: list[str] = Field(min_length=1)
    dependencies: list[str] = Field(min_length=1)
    kpis: list[str] = Field(min_length=1)
    limitations: list[str] = Field(min_length=1)

    def authored_text(self) -> list[str]:
        return [self.title, self.summary, self.relevance, self.overlap, *self.benefits,
                *(s.text for s in self.steps), self.timeline, self.feasibility_reason,
                self.resources, *self.risks, *self.dependencies, *self.kpis, *self.limitations]


class Considered(_Strict):
    """An idea that was looked at and deliberately not recommended."""

    title: str
    area: str
    reason: str
    findings: list[int] = Field(default_factory=list)


class Playbook(_Strict):
    version: str
    key_message: str = Field(min_length=1)  # one or two sentences for the executive summary
    authorship_note: str = Field(min_length=1)  # who or what drafted this text; always shown
    profile_mapping: list[ProfileMapping] = Field(default_factory=list)
    recommendations: list[PlaybookEntry] = Field(default_factory=list)
    considered: list[Considered] = Field(default_factory=list)


def load_playbook(path: Path = DEFAULT_PLAYBOOK_PATH) -> Playbook:
    if not path.exists():
        raise PlaybookError(f"{path} not found (confidential; kept out of git)")
    with path.open("rb") as fh:
        playbook = Playbook.model_validate(tomllib.load(fh))
    keys = Counter(r.key for r in playbook.recommendations)
    if repeated := [k for k, n in keys.items() if n > 1]:
        raise PlaybookError(f"duplicate recommendation keys: {repeated}")
    return playbook


# --- Grounding checks -------------------------------------------------------------------------


def wording_problems(texts: Iterable[str], cited: set[int], other_orgs: Iterable[str],
                     banned: Sequence[str]) -> list[str]:
    """``other_orgs``: names of known organizations that are NOT cited here."""
    text = "\n".join(texts)
    problems = []
    if MONEY.search(text):
        problems.append("contains a money amount")
    if _PERCENT.search(text):
        problems.append("contains a percentage")
    problems += [f"banned phrase {phrase!r}" for phrase in banned
                 if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text, re.IGNORECASE)]
    if loose := sorted({int(n) for n in _CITATION.findall(text)} - cited):
        problems.append(f"cites findings that are not listed as evidence: {loose}")
    problems += [f"names an organization without citing it: {name}" for name in other_orgs
                 if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE)]
    return problems


def _names(org: Organization) -> set[str]:
    raw = {org.canonical_name, re.sub(r"\s*\([^)]*\)", "", org.canonical_name),
           *(org.aliases or [])}
    return {n.strip() for n in raw if len(n.strip()) >= 6}


def uncited_org_names(session: Session, cited_orgs: set[int]) -> list[str]:
    orgs = list(session.scalars(select(Organization)))
    allowed = {n.lower() for o in orgs if o.id in cited_orgs or o.is_reference
               for n in _names(o)}
    # Single-word names are often ordinary words, so only distinctive ones are checked.
    return sorted({n for o in orgs if o.id not in cited_orgs and not o.is_reference
                   for n in _names(o) if " " in n and n.lower() not in allowed})


def resolve_needs(entry: PlaybookEntry, profile: DmvmaProfile) -> list[dict[str, str]]:
    resolved = []
    for need in entry.needs:
        if need.kind == "capability":
            items = (profile.capabilities[need.area].items
                     if need.area in profile.capabilities else [])
            hits = [(i.name, i.status) for i in items if i.name == need.match]
        else:
            pool = (profile.constraints if need.kind == "constraint"
                    else profile.strategic_implications)
            status = "documented" if need.kind == "constraint" else "working hypothesis"
            hits = [(t, status) for t in pool if t.startswith(need.match)]
        if len(hits) != 1:
            raise PlaybookError(f"{entry.key}: need {need.match!r} matches {len(hits)} "
                                f"{need.kind} entries in the DMVMA profile")
        resolved.append({"kind": need.kind, "text": hits[0][0], "status": hits[0][1]})
    return resolved


def evidence_problems(entry: PlaybookEntry, evidence: EvidenceSet,
                      bench: Benchmark) -> list[str]:
    """Reasons why current approved evidence does not support this entry."""
    items = evidence.by_id()
    problems = []
    for fid in entry.findings:
        if fid not in items:
            problems.append(f"finding #{fid} is not eligible: "
                            f"{evidence.excluded.get(fid, 'not approved or not current')}")
        elif not set(items[fid].practices) & set(entry.practices):
            problems.append(f"finding #{fid} does not show any declared practice")
    area = bench.area(entry.area)
    if not area.sufficient:
        problems.append(f"area {entry.area} is insufficiently researched ({area.reason})")
    cited = [items[f] for f in entry.findings if f in items]
    if not any(i.area == entry.area for i in cited):
        problems.append(f"no cited finding belongs to {entry.area}")
    return problems


# --- Explainable strength, priority and confidence --------------------------------------------


def evidence_strength(items: Sequence[EvidenceItem], declared: Sequence[str],
                      cfg: BenchmarkConfig) -> tuple[str, str]:
    """Moderate needs enough weight, a current example, and corroboration: one activity that
    several organizations describe."""
    rules = cfg.scoring
    themes = {p.key: p.theme or p.key for p in cfg.practices}
    weights = unit_weight(items)
    current = {i.unit for i in items if i.delivery == "implemented"}
    backers: dict[str, set[int]] = {}
    for item in items:
        for practice in set(item.practices) & set(declared):
            backers.setdefault(themes[practice], set()).add(item.org_id)
    corroborated = max((len(orgs) for orgs in backers.values()), default=0)
    moderate = (corroborated >= rules.moderate_min_orgs
                and sum(weights.values()) >= rules.moderate_min_weight
                and len(current) >= rules.moderate_min_current_units)
    orgs = len({i.org_id for i in items})
    reason = (f"{plural(len(weights), 'distinct finding')} from "
              f"{plural(orgs, 'organization')}; {len(current)} about current activity; "
              + ("the same activity is described by "
                 f"{plural(corroborated, 'organization')}" if corroborated > 1 else
                 "no two organizations describe the same activity")
              + "; all from the organizations' own websites")
    return ("moderate" if moderate else "limited"), reason


def _band(score: float, cfg: ScoringConfig) -> str:
    return "high" if score >= cfg.high_min else "medium" if score >= cfg.medium_min else "low"


def _alignment(needs: Sequence[dict[str, str]]) -> tuple[int, str]:
    """2 points for a documented constraint, 1 for a leadership working hypothesis, 1 for a
    capability that is not yet established; capped at 3."""
    kinds = {n["kind"] for n in needs}
    open_item = any(n["kind"] == "capability" and n["status"] != "implemented" for n in needs)
    parts = ([("a documented constraint", 2)] if "constraint" in kinds else []) \
        + ([("a leadership working hypothesis", 1)] if "hypothesis" in kinds else []) \
        + ([("a capability that is not yet established", 1)] if open_item else [])
    if not parts:
        return 1, "Extends a capability DMVMA already has"
    return min(3, sum(p for _, p in parts)), "Answers " + ", ".join(t for t, _ in parts)


def score_entry(entry: PlaybookEntry, needs: Sequence[dict[str, str]],
                items: Sequence[EvidenceItem], config: BenchmarkConfig) -> dict[str, Any]:
    cfg = config.scoring
    strength, strength_reason = evidence_strength(items, entry.practices, config)
    alignment, alignment_reason = _alignment(needs)
    ratings = {
        "alignment": (alignment, alignment_reason),
        "evidence": (STRENGTH_RATING[strength], strength_reason),
        "feasibility": (entry.feasibility, entry.feasibility_reason),
        "resources": ({"low": 3, "medium": 2, "high": 1}[entry.effort],
                      f"{entry.effort.capitalize()} effort (3 is the lightest)"),
    }

    def total(weights: dict[str, float]) -> float:
        return round(sum(ratings[k][0] * w for k, w in weights.items()) / sum(weights.values()),
                     4)

    caps = ([(cfg.limited_evidence_cap, "limited evidence")] if strength == "limited" else []) \
        + ([(cfg.passive_action_cap, f"a {entry.action!r} action is not something to start now")]
           if entry.action in PASSIVE_ACTIONS else [])

    def capped(band: str) -> str:
        return min([band, *(c for c, _ in caps)], key=LEVEL_ORDER.__getitem__)

    score = total(cfg.weights)
    band = capped(_band(score, cfg))
    # Would a reasonable person with other weights land in the same band? Equal weights, and
    # each criterion doubled in turn.
    variants = [dict.fromkeys(cfg.weights, 1.0)] + [
        cfg.weights | {k: cfg.weights[k] * 2} for k in cfg.weights]
    others = sorted({capped(_band(total(v), cfg)) for v in variants} - {band},
                    key=LEVEL_ORDER.__getitem__)
    return {
        "ratings": {k: {"rating": r, "weight": cfg.weights[k], "reason": why}
                    for k, (r, why) in ratings.items()},
        "score": score, "band": band,
        "caps": [why for cap, why in caps
                 if LEVEL_ORDER[_band(score, cfg)] > LEVEL_ORDER[cap]],
        "stable": not others, "other_bands": others,
        "note": "Structured judgement used for ordering; not a probability or forecast.",
        "evidence_strength": strength, "facts": len(unit_weight(items)),
    }


def confidence_for(strength: str, items: Sequence[EvidenceItem],
                   needs: Sequence[dict[str, str]]) -> tuple[str, str]:
    """How well-founded the recommendation is, not how likely it is to work. 'high' would need
    independent (third-party) evidence, which has not been collected."""
    documented = any(n["kind"] == "constraint" for n in needs)
    general = any(not i.specific_scope and i.delivery == "implemented" for i in items)
    if strength != "limited" and documented and general:
        return "medium", ("More than one organization describes the same activity, and it "
                          "answers a documented DMVMA constraint. It is not high because the "
                          "sources are the organizations' own websites.")
    reasons = ([] if strength != "limited" else ["peer evidence is limited"]) \
        + ([] if documented else ["the DMVMA need is a hypothesis or capability gap"]) \
        + ([] if general else ["no general, current peer example"])
    return "low", "Low because " + "; ".join(reasons) + "."


# --- Generation -------------------------------------------------------------------------------

CONTENT_FIELDS = ("key", "title", "summary", "category", "action", "relevance_to_dmvma",
                  "dmvma_needs", "dmvma_overlap_note", "benefit_hypotheses", "steps", "timeline",
                  "resources", "risks", "dependencies", "kpis", "evidence_limitations", "effort",
                  "priority", "priority_detail", "evidence_strength", "confidence",
                  "confidence_reason", "method_version", "playbook_version")


# Until 2026-12-23 reasons said "independent facts". That promised too much: the sources are the
# organizations' own websites. Stored rows and hashes keep the old words, so the change of wording
# neither edits a reviewed row nor turns it into a new, unreviewed version.
OLD_WORDING, WORDING = "independent fact", "distinct finding"


def shown_reason(reason: str) -> str:
    """A stored reason in today's words. For display only."""
    return reason.replace(OLD_WORDING, WORDING)


def _in_old_wording(content: dict[str, Any]) -> dict[str, Any]:
    detail = content["priority_detail"]
    ratings = {k: v | {"reason": v["reason"].replace(WORDING, OLD_WORDING)}
               for k, v in detail["ratings"].items()}
    return content | {"priority_detail": detail | {"ratings": ratings}}


def recommendation_hash(rec: Recommendation, findings: Iterable[RecommendationFinding]) -> str:
    """Exactly what a reviewer sees, including the approved evidence behind it."""
    return stable_hash([{f: getattr(rec, f) for f in CONTENT_FIELDS} | {"version": rec.version},
                        sorted([link.finding_id, link.finding_hash, sorted(link.tags)]
                               for link in findings)])


def links_for(session: Session,
              rec_ids: Iterable[int]) -> dict[int, list[RecommendationFinding]]:
    out: dict[int, list[RecommendationFinding]] = {i: [] for i in rec_ids}
    for link in session.scalars(select(RecommendationFinding).where(
            RecommendationFinding.recommendation_id.in_(list(out)))
            .order_by(RecommendationFinding.finding_id)):
        out[link.recommendation_id].append(link)
    return out


def current_recommendations(session: Session) -> list[Recommendation]:
    recs = session.scalars(select(Recommendation).where(Recommendation.is_current.is_(True)))
    # Ties go to the recommendation with more distinct findings, then to a stable key order.
    return sorted(recs, key=lambda r: (-LEVEL_ORDER[r.priority], -r.priority_detail["score"],
                                       -r.priority_detail["facts"], r.key))


@dataclass
class GenerationReport:
    created: list[str] = field(default_factory=list)
    new_versions: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    retired: list[str] = field(default_factory=list)
    blocked: dict[str, list[str]] = field(default_factory=dict)
    stale: dict[str, list[str]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _limitations(entry: PlaybookEntry, items: Sequence[EvidenceItem]) -> list[str]:
    """Author's limits plus every caveat the reviewers' tags require (cannot be omitted)."""
    out = list(entry.limitations)
    caveats: dict[str, list[int]] = {}
    for item in items:
        for caveat in item.caveats:
            caveats.setdefault(caveat, []).append(item.id)
    out += [f"{caveat} ({', '.join(f'#{i}' for i in ids)})" for caveat, ids in caveats.items()]
    if len({i.org_id for i in items}) == 1:
        out.append("Based on a single organization.")
    return out


def _content(entry: PlaybookEntry, items: list[EvidenceItem], profile: DmvmaProfile,
             playbook: Playbook, cfg: BenchmarkConfig) -> dict[str, Any]:
    needs = resolve_needs(entry, profile)
    detail = score_entry(entry, needs, items, cfg)
    confidence, why = confidence_for(detail["evidence_strength"], items, needs)
    return {
        "key": entry.key, "title": entry.title, "summary": entry.summary,
        "category": entry.area, "action": entry.action,
        "relevance_to_dmvma": entry.relevance, "dmvma_needs": needs,
        "dmvma_overlap_note": entry.overlap, "benefit_hypotheses": entry.benefits,
        "steps": [s.model_dump() for s in entry.steps], "timeline": entry.timeline,
        "resources": entry.resources, "risks": entry.risks, "dependencies": entry.dependencies,
        "kpis": entry.kpis, "evidence_limitations": _limitations(entry, items),
        "effort": entry.effort, "priority": detail["band"], "priority_detail": detail,
        "evidence_strength": detail["evidence_strength"], "confidence": confidence,
        "confidence_reason": why, "method_version": cfg.version,
        "playbook_version": playbook.version,
    }


def validate_playbook(session: Session, playbook: Playbook, profile: DmvmaProfile,
                      evidence: EvidenceSet, cfg: BenchmarkConfig) -> None:
    """Author mistakes stop the whole run: a wrong playbook must not be half-applied."""
    items, known = evidence.by_id(), {p.key for p in cfg.practices}
    errors = []
    for entry in playbook.recommendations:
        cited_orgs = {items[f].org_id for f in entry.findings if f in items}
        problems = [f"unknown practice {p!r}" for p in entry.practices if p not in known]
        if entry.area not in profile.capabilities:
            problems.append(f"unknown capability area {entry.area!r}")
        problems += [f"benefit is not phrased as a possibility: {b!r}" for b in entry.benefits
                     if not _HEDGE.search(b)]
        # If a cited finding lost eligibility its organization is unknown here; that case is
        # reported as an evidence problem, not as a wording mistake.
        others = (uncited_org_names(session, cited_orgs)
                  if all(f in items for f in entry.findings) else [])
        problems += wording_problems(entry.authored_text(), set(entry.findings), others,
                                     cfg.wording.banned_phrases)
        resolve_needs(entry, profile)
        errors += [f"{entry.key}: {p}" for p in problems]
    for idea in playbook.considered:  # context only: an ineligible citation is just not shown
        cited_orgs = {items[f].org_id for f in idea.findings if f in items}
        others = (uncited_org_names(session, cited_orgs)
                  if all(f in items for f in idea.findings) else [])
        errors += [f"considered {idea.title!r}: {p}" for p in wording_problems(
            [idea.title, idea.reason], set(idea.findings), others, cfg.wording.banned_phrases)]
    errors += [f"key message or authorship note: {p}" for p in wording_problems(
        [playbook.key_message, playbook.authorship_note], set(), uncited_org_names(session, set()),
        cfg.wording.banned_phrases)]
    if errors:
        raise PlaybookError("; ".join(errors))


def generate(session: Session, playbook: Playbook, profile: DmvmaProfile, evidence: EvidenceSet,
             bench: Benchmark, cfg: BenchmarkConfig, now: datetime,
             run_id: int | None = None) -> GenerationReport:
    if not profile.approved:
        raise PlaybookError("the DMVMA profile is not approved")
    validate_playbook(session, playbook, profile, evidence, cfg)
    report = GenerationReport()
    current = {r.key: r for r in current_recommendations(session)}
    items = evidence.by_id()
    for entry in playbook.recommendations:
        previous = current.pop(entry.key, None)
        problems = evidence_problems(entry, evidence, bench)
        if not problems and entry.action == "adopt":
            strength, _ = evidence_strength([items[f] for f in entry.findings],
                                            entry.practices, cfg)
            if STRENGTH_RATING[strength] < STRENGTH_RATING[cfg.scoring.adopt_min_strength]:
                problems.append(f"'adopt' needs {cfg.scoring.adopt_min_strength} evidence, "
                                f"found {strength}")
        if problems:  # an existing version stays on record; refresh_staleness flags it
            report.blocked[entry.key] = problems
            continue
        cited = [items[f] for f in sorted(set(entry.findings))]
        content = _content(entry, cited, profile, playbook, cfg)
        # The playbook version is metadata: editing one entry must not reopen approved others.
        digest = stable_hash([
            _in_old_wording(content) | {"playbook_version": None},
            [[i.id, i.content_hash, list(i.tags), list(i.practices)] for i in cited]])
        if previous is not None and previous.input_hash == digest:
            report.unchanged.append(entry.key)
            continue
        if previous is not None:
            previous.is_current, previous.inactive_reason = False, "superseded"
            session.flush()  # frees the one-current-version-per-key slot
        rec = Recommendation(**content, version=previous.version + 1 if previous
                             else _next_version(session, entry.key), generator=GENERATOR,
                             input_hash=digest, contains_internal_context=True, run_id=run_id,
                             generated_at=now)
        session.add(rec)
        session.flush()
        session.add_all(RecommendationFinding(
            recommendation_id=rec.id, finding_id=i.id, finding_hash=i.content_hash,
            review_id=i.review_id, tags=list(i.tags), practices=list(i.practices))
            for i in cited)
        (report.new_versions if previous else report.created).append(entry.key)
    for key, rec in current.items():
        rec.is_current, rec.inactive_reason = False, "removed_from_playbook"
        report.retired.append(key)
    session.flush()
    report.stale = refresh_staleness(session, evidence)
    return report


def _next_version(session: Session, key: str) -> int:
    versions = session.scalars(select(Recommendation.version).where(Recommendation.key == key))
    return max(versions, default=0) + 1


# --- Staleness and publication ----------------------------------------------------------------


def stale_reasons(links: Iterable[RecommendationFinding], evidence: EvidenceSet) -> list[str]:
    items, reasons = evidence.by_id(), []
    links = list(links)
    if not links:
        return ["no supporting evidence on record"]
    for link in links:
        item = items.get(link.finding_id)
        if item is None:
            why = evidence.excluded.get(link.finding_id, "no longer approved or current")
            reasons.append(f"#{link.finding_id}: {why}")
        elif item.content_hash != link.finding_hash:
            reasons.append(f"#{link.finding_id}: content changed since it was cited")
        elif sorted(item.tags) != sorted(link.tags):
            reasons.append(f"#{link.finding_id}: reviewer qualifications changed")
    return reasons


def refresh_staleness(session: Session, evidence: EvidenceSet) -> dict[str, list[str]]:
    recs = current_recommendations(session)
    links = links_for(session, [r.id for r in recs])
    out = {}
    for rec in recs:
        reasons = stale_reasons(links[rec.id], evidence)
        rec.evidence_state = "stale" if reasons else "current"
        rec.stale_reasons = reasons
        if reasons:
            out[rec.key] = reasons
    session.flush()
    return out


def publishable_recommendations(session: Session, evidence: EvidenceSet) -> list[Recommendation]:
    """The ONLY recommendations that may be presented as final: current version, approved by a
    human for exactly this content, and all evidence still approved, unchanged and current.
    Recomputed on every call; the stored ``evidence_state`` is not trusted."""
    approved = [r for r in current_recommendations(session) if r.review_status == "approved"]
    links = links_for(session, [r.id for r in approved])
    out = []
    for rec in approved:
        last = session.scalars(select(RecommendationReview).where(
            RecommendationReview.recommendation_id == rec.id)
            .order_by(RecommendationReview.id.desc()).limit(1)).first()
        if (last is not None and last.decision == "approved"
                and last.content_hash == recommendation_hash(rec, links[rec.id])
                and not stale_reasons(links[rec.id], evidence)):
            out.append(rec)
    return out


# --- Human review (CSV round-trip, same contract as findings) ---------------------------------

REVIEW_COLUMNS = ["recommendation_id", "key", "version", "content_hash", "title", "action",
                  "area", "priority", "confidence", "evidence_strength", "evidence_state",
                  "finding_ids", "summary", "review_status", "decision", "reviewer",
                  "review_note"]


def _review_values(rec: Recommendation) -> dict[str, str]:
    return {"key": rec.key, "version": str(rec.version), "title": rec.title,
            "action": rec.action, "area": rec.category, "priority": rec.priority,
            "confidence": rec.confidence, "summary": rec.summary}


def export_recommendation_reviews(session: Session, path: Path) -> int:
    recs = current_recommendations(session)
    links = links_for(session, [r.id for r in recs])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, REVIEW_COLUMNS)
        writer.writeheader()
        for rec in recs:
            row = _review_values(rec) | {
                "recommendation_id": rec.id,
                "content_hash": recommendation_hash(rec, links[rec.id]),
                "evidence_strength": rec.evidence_strength,
                "evidence_state": rec.evidence_state,
                "finding_ids": ";".join(str(link.finding_id) for link in links[rec.id]),
                "review_status": rec.review_status, "decision": "", "reviewer": "",
                "review_note": ""}
            writer.writerow({k: csv_safe(v) for k, v in row.items()})
    return len(recs)


def record_recommendation_decision(
        session: Session, rec: Recommendation, digest: str, decision: str, reviewer: str,
        note: str | None, now: datetime, *, source: str,
        reviewer_user_id: uuid.UUID | None = None) -> bool:
    """Shared by the CSV import and the web app. ``digest`` is the ``recommendation_hash`` the
    reviewer saw; callers compare it first. False = same decision already on record."""
    if (rec.review_status, rec.reviewed_by, rec.review_note) == (decision, reviewer, note):
        return False
    session.add(RecommendationReview(
        recommendation_id=rec.id, decision=decision, previous_status=rec.review_status,
        reviewer=reviewer, note=note, content_hash=digest, source_file=source[:300],
        reviewer_user_id=reviewer_user_id, reviewed_at=now))
    rec.review_status, rec.reviewed_by = decision, reviewer
    rec.review_note, rec.reviewed_at = note, now
    return True


def import_recommendation_reviews(session: Session, path: Path, evidence: EvidenceSet,
                                  now: datetime) -> ImportReport:
    """All-or-nothing. Rejects edited content, superseded versions, and approval of anything
    whose evidence is no longer eligible. Every applied decision is appended to history."""
    report, raw = ImportReport(), path.read_bytes()
    file_ref = f"{path.name}#sha256:{hashlib.sha256(raw).hexdigest()[:16]}"[-300:]
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    if missing := set(REVIEW_COLUMNS) - set(reader.fieldnames or []):
        report.errors.append(f"missing columns: {sorted(missing)}")
        return report
    rows = list(reader)
    ids = Counter(r["recommendation_id"].strip() for r in rows)
    planned = []
    for n, row in enumerate(rows, start=2):
        rid = row["recommendation_id"].strip()
        rec = session.get(Recommendation, int(rid)) if rid.isdigit() else None
        if rec is None or ids[rid] > 1:
            report.errors.append(f"line {n}: unknown or repeated recommendation_id {rid!r}")
            continue
        links = links_for(session, [rec.id])[rec.id]
        digest = recommendation_hash(rec, links)
        edited = [k for k, v in _review_values(rec).items() if csv_unsafe(row[k]) != v]
        if not rec.is_current or row["content_hash"].strip() != digest or edited:
            report.errors.append(f"line {n}: {rec.key} changed since export"
                                 + (f" (edited {edited})" if edited else "")
                                 + "; re-export and review again")
            continue
        choice = row["decision"].strip().lower()
        if not choice:
            report.blank += 1
            continue
        reviewer = row["reviewer"].strip()[:120]
        if choice not in DECISIONS or not reviewer:
            report.errors.append(f"line {n}: needs a valid decision (approve or reject) and "
                                 "a reviewer")
            continue
        decision = DECISIONS[choice]
        if decision == "approved" and (reasons := stale_reasons(links, evidence)):
            report.errors.append(f"line {n}: {rec.key} has stale evidence: {reasons}")
            continue
        planned.append((rec, decision, reviewer, row["review_note"].strip() or None, digest))
    if report.errors:
        return report
    for rec, decision, reviewer, note, digest in planned:
        if record_recommendation_decision(session, rec, digest, decision, reviewer, note, now,
                                          source=file_ref):
            report.applied += 1
        else:
            report.unchanged += 1
    session.flush()
    return report
