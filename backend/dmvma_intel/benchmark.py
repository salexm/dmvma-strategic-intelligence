"""Phase 5 qualitative benchmark: approved evidence per organization and capability area.

Four things are reported separately and never combined into a score:

- state: observed (described as currently delivered), described (delivery not established),
  historical, or unknown. Unknown means "no approved evidence", never "does not do this";
- maturity: breadth of publicly described practices (one or several). It says nothing about
  quality or effectiveness, and it is a lower bound because only approved evidence counts;
- coverage: how much approved evidence exists;
- confidence: how safely the cell can be read.

The DMVMA side comes from the approved private profile; this module sends it nowhere.
Return types are Pydantic models so a future API can serialize them unchanged.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from dmvma_intel.config import BenchmarkConfig
from dmvma_intel.evidence import EvidenceItem, EvidenceSet, unit_weight
from dmvma_intel.models import (
    CAPABILITY_AREAS,
    CapabilityAssessment,
    Finding,
    Organization,
)
from dmvma_intel.profile import DmvmaProfile

AREA_LABELS = {
    "artist_access_development": "Artist development",
    "funding_resilience": "Funding diversification",
    "local_promotion_events": "Live events and paid opportunities",
    "wellness_accessibility": "Wellness and referrals",
    "digital_utility_trust": "Digital tools",
    "marketing_outreach": "Marketing and outreach",
    "partnerships": "Partnerships",
    "volunteer_sustainability": "Volunteer sustainability",
}


def stable_hash(payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


class PracticeObservation(BaseModel):
    practice: str
    label: str
    delivery: str
    finding_ids: list[int]


class Cell(BaseModel):
    org_id: int
    org_name: str
    area: str
    state: Literal["observed", "described", "historical", "unknown"]
    maturity: Literal["single_practice", "multiple_practices"] | None
    coverage: Literal["none", "limited", "moderate", "good"]
    confidence: Literal["low", "medium", "high"] | None
    evidence_units: int
    source_pages: int
    unreviewed_findings: int
    practices: list[PracticeObservation]
    caveats: list[str]
    finding_ids: list[int]
    rationale: str


class AreaSummary(BaseModel):
    area: str
    label: str
    in_focus: bool
    sufficient: bool  # enough approved evidence across peers to support recommendations
    peers_with_evidence: int
    evidence_units: int
    reason: str


class PracticeComparison(BaseModel):
    """One practice: which peers describe it, and what DMVMA's profile documents."""

    practice: str
    label: str
    area: str
    current_peers: list[str]
    other_peers: list[str]  # historical, planned, or delivery unknown
    finding_ids: list[int]
    dmvma_status: str       # a profile status, or "not_documented"
    dmvma_item: str | None
    reading: Literal["insufficient_evidence", "no_current_example", "already_in_place",
                     "started_or_unproven", "potential_opportunity"]


class PeerPractice(BaseModel):
    """One practice seen at peers, without any reference to DMVMA's own profile."""

    practice: str
    label: str
    area: str
    current_peers: list[str]
    other_peers: list[str]  # historical, planned, or delivery unknown
    finding_ids: list[int]


class PeerBenchmark(BaseModel):
    """The public-evidence half of the benchmark. Needs no confidential input."""

    model_config = ConfigDict(frozen=True)

    method_version: str
    cells: list[Cell]
    areas: list[AreaSummary]
    practices: list[PeerPractice]


class DmvmaArea(BaseModel):
    area: str
    summary: str
    items: list[dict[str, str]]


class Benchmark(BaseModel):
    model_config = ConfigDict(frozen=True)

    method_version: str
    cells: list[Cell]
    areas: list[AreaSummary]
    practices: list[PracticeComparison]
    dmvma: list[DmvmaArea]
    constraints: list[str]

    def area(self, key: str) -> AreaSummary:
        return next(a for a in self.areas if a.area == key)


class ProfileMapping(BaseModel):
    """Private mapping from a generic practice to one named item of the DMVMA profile."""

    model_config = ConfigDict(extra="forbid")

    practice: str
    area: str
    item: str


class MappingError(ValueError):
    pass


def profile_status(profile: DmvmaProfile, area: str, item: str) -> str:
    for candidate in profile.capabilities[area].items if area in profile.capabilities else []:
        if candidate.name == item:
            return candidate.status
    raise MappingError(f"DMVMA profile has no item {item!r} in {area}")


def _state(items: Sequence[EvidenceItem]) -> str:
    deliveries = {i.delivery for i in items}
    if not deliveries:
        return "unknown"
    if "implemented" in deliveries:
        return "observed"
    return "historical" if deliveries == {"historical"} else "described"


def _cell(org: Organization, area: str, items: list[EvidenceItem], unreviewed: int,
          cfg: BenchmarkConfig) -> Cell:
    levels, labels = cfg.benchmark, {p.key: p.label for p in cfg.practices}
    state = _state(items)
    units, pages = len({i.unit for i in items}), len({i.page_id for i in items})
    observations = []
    for practice in (p.key for p in cfg.practices if p.area == area):
        matching = [i for i in items if practice in i.practices]
        if matching:
            deliveries = {i.delivery for i in matching}
            observations.append(PracticeObservation(
                practice=practice, label=labels[practice],
                delivery="implemented" if "implemented" in deliveries else
                "historical" if deliveries == {"historical"} else "unknown",
                finding_ids=[i.id for i in matching]))
    current = [o for o in observations if o.delivery == "implemented"]
    maturity = (None if state != "observed" or not current else
                "multiple_practices" if len(current) > 1 else "single_practice")
    coverage = ("none" if units == 0 else "good" if units >= levels.coverage_good_units else
                "moderate" if units >= levels.coverage_moderate_units else "limited")
    solid = (state == "observed" and units >= levels.confidence_medium_units
             and pages >= levels.confidence_medium_pages
             and sum(unit_weight(items).values()) >= levels.confidence_medium_units)
    confidence = None if state == "unknown" else "medium" if solid else "low"
    if state == "unknown":
        rationale = "No approved evidence. This is a research gap, not proof of absence."
    else:
        rationale = (f"{plural(units, 'distinct finding')} from {plural(pages, 'page')} of the "
                     f"organization's own website; {plural(len(current), 'practice')} described "
                     "as current.")
    if unreviewed:
        rationale += f" Not reviewed and not used: {plural(unreviewed, 'collected finding')}."
    return Cell(org_id=org.id, org_name=org.canonical_name, area=area, state=state,
                maturity=maturity, coverage=coverage, confidence=confidence,
                evidence_units=units, source_pages=pages, unreviewed_findings=unreviewed,
                practices=observations,
                caveats=sorted({c for i in items for c in i.caveats}),
                finding_ids=[i.id for i in items], rationale=rationale)


def _area_summary(area: str, cells: list[Cell], cfg: BenchmarkConfig) -> AreaSummary:
    peers = sum(c.state != "unknown" for c in cells)
    units = sum(c.evidence_units for c in cells)
    in_focus = area in cfg.focus_areas
    need = cfg.benchmark
    enough = peers >= need.area_min_orgs and units >= need.area_min_units
    reason = (f"{plural(units, 'distinct finding')} from {peers} of "
              f"{plural(len(cells), 'organization')}"
              + ("" if enough else f" (we need at least {need.area_min_units} findings from "
                                   f"{need.area_min_orgs} organizations)")
              + ("" if in_focus else "; not part of the first focus areas"))
    return AreaSummary(area=area, label=AREA_LABELS[area], in_focus=in_focus,
                       sufficient=enough and in_focus, peers_with_evidence=peers,
                       evidence_units=units, reason=reason)


def _peer_practices(cells: list[Cell], cfg: BenchmarkConfig) -> list[PeerPractice]:
    out = []
    for practice in cfg.practices:
        seen = [(c.org_name, o) for c in cells if c.area == practice.area
                for o in c.practices if o.practice == practice.key]
        if seen:
            out.append(PeerPractice(
                practice=practice.key, label=practice.label, area=practice.area,
                current_peers=[name for name, o in seen if o.delivery == "implemented"],
                other_peers=[name for name, o in seen if o.delivery != "implemented"],
                finding_ids=sorted(i for _, o in seen for i in o.finding_ids)))
    return out


def _comparisons(peers: list[PeerPractice], areas: list[AreaSummary],
                 profile: DmvmaProfile, mapping: Sequence[ProfileMapping],
                 cfg: BenchmarkConfig) -> list[PracticeComparison]:
    known = {p.key for p in cfg.practices}
    mapped: dict[str, tuple[str, str]] = {}
    for m in mapping:
        if m.practice not in known:
            raise MappingError(f"unknown practice {m.practice!r}")
        mapped[m.practice] = (m.item, profile_status(profile, m.area, m.item))
    sufficient = {a.area: a.sufficient for a in areas}
    out = []
    for peer in peers:
        item, status = mapped.get(peer.practice, (None, "not_documented"))
        reading = ("insufficient_evidence" if not sufficient[peer.area] else
                   "no_current_example" if not peer.current_peers else
                   "already_in_place" if status == "implemented" else
                   "potential_opportunity" if status == "not_documented" else
                   "started_or_unproven")
        out.append(PracticeComparison(**peer.model_dump(), dmvma_status=status, dmvma_item=item,
                                      reading=reading))
    return out


def finding_counts(session: Session) -> list[tuple[int, str, str, int]]:
    """(org_id, capability_area, review_status, count)."""
    return [tuple(r) for r in session.execute(
        select(Finding.org_id, Finding.capability_area, Finding.review_status, func.count())
        .group_by(Finding.org_id, Finding.capability_area, Finding.review_status))]


def build_peer_benchmark(session: Session, evidence: EvidenceSet, cfg: BenchmarkConfig,
                         counts: Sequence[tuple[int, str, str, int]]) -> PeerBenchmark:
    """Pure computation (no writes). Covers every researched peer in all eight areas.
    ``counts`` is passed in because a viewer's session cannot see unreviewed findings."""
    orgs = list(session.scalars(select(Organization).options(
        load_only(Organization.canonical_name)).where(
        Organization.id.in_({org_id for org_id, *_ in counts}),
        Organization.is_reference.is_(False),
        Organization.operating_status != "historical").order_by(Organization.canonical_name)))
    unreviewed = {(o, a): n for o, a, status, n in counts if status == "pending"}
    cells = [_cell(org, area, evidence.where(org_id=org.id, area=area),
                   unreviewed.get((org.id, area), 0), cfg)
             for area in CAPABILITY_AREAS for org in orgs]
    areas = [_area_summary(a, [c for c in cells if c.area == a], cfg) for a in CAPABILITY_AREAS]
    return PeerBenchmark(method_version=cfg.version, cells=cells, areas=areas,
                         practices=_peer_practices(cells, cfg))


def build_benchmark(session: Session, evidence: EvidenceSet, profile: DmvmaProfile,
                    mapping: Sequence[ProfileMapping], cfg: BenchmarkConfig) -> Benchmark:
    """The peer benchmark plus the comparison with DMVMA's confidential profile."""
    if not profile.approved:
        raise MappingError("the DMVMA profile is not approved")
    peers = build_peer_benchmark(session, evidence, cfg, finding_counts(session))
    dmvma = [DmvmaArea(area=a, summary=profile.capabilities[a].summary,
                       items=[i.model_dump() for i in profile.capabilities[a].items])
             for a in CAPABILITY_AREAS]
    return Benchmark(method_version=cfg.version, cells=peers.cells, areas=peers.areas,
                     practices=_comparisons(peers.practices, peers.areas, profile, mapping, cfg),
                     dmvma=dmvma, constraints=list(profile.constraints))


def save_benchmark(session: Session, bench: Benchmark, now: datetime) -> dict[str, int]:
    """Idempotent: a row is rewritten only when its content changed. Only competitor-side,
    public-evidence results are stored; the DMVMA profile stays in its private file."""
    existing = {(r.org_id, r.capability_area): r for r in session.scalars(
        select(CapabilityAssessment).where(
            CapabilityAssessment.method_version == bench.method_version))}
    counts = {"created": 0, "updated": 0, "unchanged": 0, "removed": 0}
    for cell in bench.cells:
        values = cell.model_dump(exclude={"org_id", "org_name", "area"})
        digest = stable_hash(values)
        row = existing.pop((cell.org_id, cell.area), None)
        if row is not None and row.input_hash == digest:
            counts["unchanged"] += 1
            continue
        if row is None:
            row = CapabilityAssessment(org_id=cell.org_id, capability_area=cell.area,
                                       method_version=bench.method_version)
            session.add(row)
            counts["created"] += 1
        else:
            counts["updated"] += 1
        for name, value in values.items():
            setattr(row, name, value)
        row.input_hash, row.computed_at = digest, now
    for row in existing.values():  # organization no longer an eligible peer
        session.delete(row)
        counts["removed"] += 1
    session.flush()
    return counts
