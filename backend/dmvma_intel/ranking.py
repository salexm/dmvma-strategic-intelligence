"""Explainable competitor relevance ranking (Stage A: rules + keyword baseline).

Design:
- **Leakage prevention by construction.** ``OrgFeatures`` carries only *descriptive*
  fields (name, mission, audience, type, programs, strategies, geography, website). Prior
  analyst judgements in the inventory (competitor classification, categories, "overlap
  with DMVMA" notes, findings, source titles) are not features, so the scorer cannot read
  them — and evaluation against human labels stays honest.
- **Unknown ≠ 0.** Each criterion returns 0–3 or ``None``. The raw score is a weighted
  mean over *known* criteria; ``coverage`` is reported separately; the ranking score
  shrinks toward a prior when coverage is low, so sparse records neither win nor vanish.
- **Tier ≠ relevance.** A strong benchmark in another city can be very relevant without
  being a local competitor, so tiering uses explicit rules over the criteria.
- **Phase 3 hook.** ``semantic_similarity`` is a criterion whose weight is 0 and value
  ``None`` until embeddings of *public* web text exist; hybrid ranking is a config change.
"""

from __future__ import annotations

import math
import re
import tomllib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from dmvma_intel.config import REPO_ROOT
from dmvma_intel.models import CAPABILITY_AREAS, TIERS, Organization
from dmvma_intel.normalize import Gazetteer, is_social_url, split_multi

RANKING_CONFIG_PATH = REPO_ROOT / "config" / "ranking.toml"

CRITERIA = (
    "mission_alignment",
    "audience_overlap",
    "geographic_relevance",
    "program_overlap",
    "operating_model",
    "organizational_scale",
    "semantic_similarity",
)
# Inventory fields that encode prior judgements about DMVMA relevance. Never features.
EXCLUDED_FROM_SCORING = (
    "prior_classification",
    "prior_category",
    "prior_other_categories",
    "prior_overlap_notes",
    "prior_findings",
    "source_references",
)
# Program terms showing direct support to artists/venues (grants, relief) — evidence that an
# artist-access or funding capability is the organization's specialism.
DIRECT_AID_TERMS = frozenset({
    "artist grant", "microgrant", "grant", "financial assistance", "emergency fund",
    "relief fund", "direct support", "fellowship",
})
SPECIALISED_AREAS = frozenset({
    "wellness_accessibility", "artist_access_development", "digital_utility_trust",
    "funding_resilience",
})


# --- Configuration -------------------------------------------------------------------------------


class ScoringConfig(BaseModel):
    min_description_chars: int
    min_audience_chars: int
    prior: float
    unclassified_below_coverage: float
    low_relevance_below: float


class ShortlistConfig(BaseModel):
    size: int
    require_website: bool
    quotas: dict[str, int]


class PilotConfig(BaseModel):
    quotas: dict[str, int]


class TaxonomyConfig(BaseModel):
    music_context: list[str]
    peer_model: list[str]
    mission: dict[str, list[str]]
    audience: dict[str, list[str]]
    capabilities: dict[str, list[str]]
    operating_model: dict[str, list[str]]
    scale: dict[str, list[str]]


class GeographyConfig(BaseModel):
    qualifiers_deprioritised: list[str]
    international: list[str]
    dmv: list[str]
    national: list[str]
    us_regional: list[str]


class SemanticConfig(BaseModel):
    cosine_thresholds: tuple[float, float, float]


class RankingConfig(BaseModel):
    version: str
    weights: dict[str, float]
    scoring: ScoringConfig
    geography_scores: dict[str, int]
    shortlist: ShortlistConfig
    pilot: PilotConfig
    taxonomy: TaxonomyConfig
    geography: GeographyConfig
    semantic: SemanticConfig

    @model_validator(mode="after")
    def _validate(self) -> RankingConfig:
        if set(self.weights) != set(CRITERIA):
            raise ValueError(f"weights must cover exactly {CRITERIA}")
        if any(w < 0 for w in self.weights.values()) or sum(self.weights.values()) <= 0:
            raise ValueError("weights must be non-negative with a positive sum")
        if set(self.taxonomy.capabilities) != set(CAPABILITY_AREAS):
            raise ValueError("taxonomy.capabilities must cover every capability area")
        for tier in (*self.shortlist.quotas, *self.pilot.quotas):
            if tier not in TIERS:
                raise ValueError(f"unknown tier in quotas: {tier}")
        return self

    def gazetteer(self) -> Gazetteer:
        g = self.geography
        return Gazetteer(
            {"international": g.international, "dmv": g.dmv, "national": g.national,
             "us_regional": g.us_regional},
            g.qualifiers_deprioritised,
        )


def load_ranking_config(path: Path = RANKING_CONFIG_PATH) -> RankingConfig:
    with path.open("rb") as fh:
        return RankingConfig.model_validate(tomllib.load(fh))


# --- Term matching -------------------------------------------------------------------------------


class TermMatcher:
    """Word-boundary matching with simple inflections (s/es/ing/ed), case-insensitive."""

    def __init__(self, groups: dict[str, list[str]]):
        self._groups = {
            g: [(t, re.compile(r"(?<![a-z0-9])" + re.escape(t.lower())
                               + r"(?:s|es|ing|ed)?(?![a-z0-9])")) for t in terms]
            for g, terms in groups.items()
        }

    def match(self, text: str | None) -> dict[str, list[str]]:
        if not text:
            return {}
        lowered = text.lower().replace("’", "'")
        out: dict[str, list[str]] = {}
        for group, patterns in self._groups.items():
            hits = [term for term, pattern in patterns if pattern.search(lowered)]
            if hits:
                out[group] = hits
        return out


def _join(*parts: str | None) -> str:
    return " | ".join(p for p in parts if p)


# --- Features (descriptive fields only) ----------------------------------------------------------


@dataclass(frozen=True)
class OrgFeatures:
    key: str
    name: str
    website: str | None
    geo_scope: str
    mission: str | None = None
    audience: str | None = None
    org_type: str | None = None
    programs: str | None = None
    strategies: str | None = None

    @classmethod
    def from_org(cls, org: Any) -> OrgFeatures:
        """Build from an ``Organization`` row or an ingest ``OrgRecord`` (same attributes)."""
        row = getattr(org, "inventory_row", None) or {}
        strategies = " | ".join(split_multi(row.get("strategies"))) or None
        return cls(
            key=org.normalized_name,
            name=org.canonical_name,
            website=org.website_url,
            geo_scope=org.geo_scope or "unknown",
            mission=org.mission,
            audience=org.audience,
            org_type=org.org_type,
            programs=org.programs,
            strategies=strategies,
        )

    def document(self) -> str:
        """Text used by the keyword baseline (same allowed fields as the rules)."""
        return _join(self.name, self.mission, self.audience, self.org_type, self.programs,
                     self.strategies)


# --- Criteria ------------------------------------------------------------------------------------


@dataclass
class CriterionResult:
    score: int | None
    weight: float
    evidence: dict[str, Any] = field(default_factory=dict)
    note: str = ""


@dataclass
class Assessment:
    key: str
    name: str
    website: str | None
    geo_scope: str
    criteria: dict[str, CriterionResult]
    raw_score: float | None
    coverage: float
    ranking_score: float
    capability_areas: list[str]
    operating_label: str | None
    has_music_context: bool
    peer_model_terms: list[str] = field(default_factory=list)
    tier: str | None = None
    tier_reason: str = ""
    keyword_score: float | None = None

    def unknown_criteria(self) -> list[str]:
        return [c for c, r in self.criteria.items() if r.weight > 0 and r.score is None]

    def criterion_json(self) -> dict[str, Any]:
        return {c: {"score": r.score, "weight": r.weight, "evidence": r.evidence, "note": r.note}
                for c, r in self.criteria.items()}

    def explanation(self, version: str) -> dict[str, Any]:
        known_w = sum(r.weight for r in self.criteria.values() if r.score is not None)
        contributions = [
            {"criterion": c, "score": r.score, "weight": r.weight,
             "contribution": round(r.weight * r.score / known_w, 3) if known_w else None,
             "evidence": r.evidence, "note": r.note}
            for c, r in self.criteria.items() if r.weight > 0 and r.score is not None
        ]
        raw = f"{self.raw_score:.2f}" if self.raw_score is not None else "n/a"
        return {
            "version": version,
            "summary": (f"Ranking score {self.ranking_score:.2f}/3 (raw {raw}, evidence "
                        f"coverage {self.coverage:.0%}). Tier: {self.tier or 'unclassified'} — "
                        f"{self.tier_reason}"),
            "contributions": sorted(contributions, key=lambda x: -(x["contribution"] or 0)),
            "unknown_criteria": self.unknown_criteria(),
            "capability_areas": self.capability_areas,
            "tier_reason": self.tier_reason,
            "keyword_baseline": self.keyword_score,
            "not_scored": "Prior classifications, categories, overlap notes, findings and "
                          "source titles are shown for context but never used as features.",
        }


class RuleScorer:
    def __init__(self, cfg: RankingConfig):
        self.cfg = cfg
        t = cfg.taxonomy
        self.music = TermMatcher({"music": t.music_context})
        self.peer = TermMatcher({"peer_model": t.peer_model})
        self.mission = TermMatcher(t.mission)
        self.audience = TermMatcher(t.audience)
        self.capabilities = TermMatcher(t.capabilities)
        self.operating = TermMatcher(t.operating_model)
        self.scale = TermMatcher(t.scale)

    def _w(self, criterion: str) -> float:
        return self.cfg.weights[criterion]

    def _substantive(self, text: str | None, minimum: int | None = None) -> bool:
        return bool(text) and len(text or "") >= (minimum or self.cfg.scoring.min_description_chars)

    def mission_alignment(self, f: OrgFeatures) -> CriterionResult:
        w = self._w("mission_alignment")
        described = _join(f.mission, f.org_type)
        if not self._substantive(described):
            return CriterionResult(None, w, note="mission/type not recorded or too brief")
        text = _join(f.name, described)
        if not self.music.match(text):
            return CriterionResult(0, w, note="recorded mission/type has no music focus")
        groups = self.mission.match(text)
        return CriterionResult(1 + min(2, len(groups)), w, evidence=groups)

    def audience_overlap(self, f: OrgFeatures) -> CriterionResult:
        w = self._w("audience_overlap")
        if not self._substantive(f.audience, self.cfg.scoring.min_audience_chars):
            return CriterionResult(None, w, note="audience not recorded")
        groups = self.audience.match(f.audience)
        # Musicians and music-industry workers are both primary audiences for DMVMA.
        primary = sum(g in groups for g in ("artists", "industry"))
        points = 3 if primary == 2 else 2 if primary == 1 else 1 if "fans" in groups else 0
        return CriterionResult(points, w, evidence=groups)

    def geographic_relevance(self, f: OrgFeatures) -> CriterionResult:
        w = self._w("geographic_relevance")
        if f.geo_scope == "unknown":
            return CriterionResult(None, w, note="geography not recorded or unrecognised")
        return CriterionResult(self.cfg.geography_scores[f.geo_scope], w,
                               evidence={"geo_scope": [f.geo_scope]})

    def program_overlap(self, f: OrgFeatures) -> tuple[CriterionResult, list[str]]:
        w = self._w("program_overlap")
        text = _join(f.programs, f.strategies, f.mission)
        if not self._substantive(_join(f.programs, f.strategies, f.mission)):
            return CriterionResult(None, w, note="programs/services not recorded"), []
        areas = self.capabilities.match(text)
        n = len(areas)
        score = 0 if n == 0 else 1 if n == 1 else 2 if n <= 3 else 3
        return CriterionResult(score, w, evidence=areas), sorted(areas)

    def operating_model(self, f: OrgFeatures) -> tuple[CriterionResult, str | None]:
        w = self._w("operating_model")
        groups = self.operating.match(_join(f.name, f.org_type, f.mission))
        nonprofit, commercial, public = (k in groups for k in ("nonprofit", "commercial", "public"))
        if nonprofit and commercial:
            label, score = "mixed", 2
        elif nonprofit:
            label, score = "nonprofit", 3
        elif public:
            label, score = "public", 1
        elif commercial:
            label, score = "commercial", 0
        else:
            return CriterionResult(None, w, note="operating model not recorded"), None
        return CriterionResult(score, w, evidence=groups, note=f"recorded as {label} "
                               "(unvalidated)"), label

    def organizational_scale(self, f: OrgFeatures) -> CriterionResult:
        w = self._w("organizational_scale")
        groups = self.scale.match(_join(f.name, f.org_type, f.mission))
        large, small = "large" in groups, "small" in groups
        if not (large or small):
            return CriterionResult(None, w, note="no scale signal recorded")
        score = 2 if (large and small) else 3 if small else 1
        return CriterionResult(score, w, evidence=groups)

    def semantic_similarity(self, cosine_value: float | None) -> CriterionResult:
        w = self._w("semantic_similarity")
        if cosine_value is None:
            return CriterionResult(None, w, note="no embedding of public web text yet (Phase 3)")
        return CriterionResult(semantic_score(cosine_value, self.cfg.semantic.cosine_thresholds),
                               w, evidence={"cosine": [f"{cosine_value:.3f}"]})

    def assess(self, f: OrgFeatures, cosine_value: float | None = None) -> Assessment:
        program, areas = self.program_overlap(f)
        operating, label = self.operating_model(f)
        criteria = {
            "mission_alignment": self.mission_alignment(f),
            "audience_overlap": self.audience_overlap(f),
            "geographic_relevance": self.geographic_relevance(f),
            "program_overlap": program,
            "operating_model": operating,
            "organizational_scale": self.organizational_scale(f),
            "semantic_similarity": self.semantic_similarity(cosine_value),
        }
        raw, coverage = aggregate(criteria)
        prior = self.cfg.scoring.prior
        ranking = prior if raw is None else coverage * raw + (1 - coverage) * prior
        has_music = bool(self.music.match(_join(f.name, f.mission, f.org_type, f.programs,
                                                f.audience)))
        # What an org *does* (mission/type), not what it is called: a "... Health Alliance"
        # that provides health navigation is a service, not a coalition.
        peer = self.peer.match(_join(f.mission, f.org_type)).get("peer_model", [])
        a = Assessment(f.key, f.name, f.website, f.geo_scope, criteria, raw, coverage,
                       min(3.0, max(0.0, ranking)), areas, label, has_music, peer)
        a.tier, a.tier_reason = assign_tier(a, self.cfg)
        return a


def aggregate(criteria: dict[str, CriterionResult]) -> tuple[float | None, float]:
    """Weighted mean over known criteria, plus coverage = known weight / total weight."""
    total = sum(r.weight for r in criteria.values() if r.weight > 0)
    known = [(r.weight, r.score) for r in criteria.values() if r.weight > 0 and r.score is not None]
    known_w = sum(w for w, _ in known)
    if not known_w:
        return None, 0.0
    return sum(w * s for w, s in known) / known_w, known_w / total


def assign_tier(a: Assessment, cfg: RankingConfig) -> tuple[str | None, str]:
    s = {c: r.score for c, r in a.criteria.items()}
    if a.coverage < cfg.scoring.unclassified_below_coverage:
        return None, (f"Unclassified: only {a.coverage:.0%} of criterion weight has evidence; "
                      "needs validation")
    if a.operating_label == "commercial":
        return "commercial_platform", "Recorded as a commercial business, not a nonprofit peer"
    if not a.has_music_context:
        if "wellness_accessibility" in a.capability_areas:
            return ("potential_partner",
                    "Non-music wellness/crisis resource: possible referral partner")
        return "low_relevance", "No music-sector focus recorded"
    if a.raw_score is not None and a.raw_score < cfg.scoring.low_relevance_below:
        return "low_relevance", f"Low overall relevance (raw {a.raw_score:.2f})"
    mission, program = s["mission_alignment"] or 0, s["program_overlap"] or 0
    audience, geo = s["audience_overlap"], s["geographic_relevance"]
    # Strong tier claims need positive evidence: a peer operating model (coalition,
    # alliance, association, ...) AND a known, overlapping audience. Unknowns never lower
    # the score, but they cannot by themselves earn the strongest classification.
    whole_org = (bool(a.peer_model_terms) and mission >= 2 and program >= 1
                 and audience is not None and audience >= 2)
    if whole_org and geo == 3:
        return "core_peer", ("DMV-based peer model (" + ", ".join(a.peer_model_terms)
                             + ") with mission, program and audience overlap")
    if whole_org:
        where = "outside the DMV" if geo is not None else "geography unknown — validate"
        return "strategic_benchmark", f"Comparable whole-organization model ({where})"
    careers = "artist_careers" in a.criteria["mission_alignment"].evidence
    aid = bool(DIRECT_AID_TERMS & set(
        a.criteria["program_overlap"].evidence.get("artist_access_development", [])))
    specialised = sorted(
        area for area in set(a.capability_areas) & SPECIALISED_AREAS
        if area in ("wellness_accessibility", "digital_utility_trust") or careers or aid
    )
    if specialised and program >= 1:
        return "capability_analog", "Specialised capability: " + ", ".join(specialised)
    if geo in (2, 3):
        return "potential_partner", "DMV or national ecosystem organization with partial overlap"
    return "low_relevance", "Partial overlap and not DMV/national"


# --- Keyword baseline (TF-IDF cosine, pure Python) -----------------------------------------------

_TOKEN = re.compile(r"[a-z][a-z0-9'-]+")
_STOPWORDS = frozenset(
    "a an and are as at be by for from has have in into is it its of on or that the their "
    "this to with who which via not no other more most also such than through".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS and len(t) > 2]


class TfidfIndex:
    """Smoothed TF-IDF over the organization corpus; cosine similarity between texts."""

    def __init__(self, documents: Iterable[str]):
        docs = [set(tokenize(d)) for d in documents]
        self.n = len(docs)
        df = Counter(t for d in docs for t in d)
        self.idf = {t: math.log((1 + self.n) / (1 + c)) + 1 for t, c in df.items()}

    def vector(self, text: str) -> dict[str, float]:
        tf = Counter(tokenize(text))
        vec = {t: c * self.idf.get(t, math.log(1 + self.n) + 1) for t, c in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    def similarity(self, a: str, b: str) -> float:
        va, vb = self.vector(a), self.vector(b)
        return sum(v * vb.get(t, 0.0) for t, v in va.items())


def keyword_scores(features: Sequence[OrgFeatures], reference_text: str) -> dict[str, float]:
    index = TfidfIndex(f.document() for f in features)
    reference = index.vector(reference_text)
    out = {}
    for f in features:
        vec = index.vector(f.document())
        out[f.key] = round(sum(v * reference.get(t, 0.0) for t, v in vec.items()), 4)
    return out


# --- Semantic hooks for Phase 3 ------------------------------------------------------------------


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        raise ValueError("vectors must have the same dimension")
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def semantic_score(cosine_value: float, thresholds: tuple[float, float, float]) -> int:
    """Map cosine similarity to the 0–3 rubric (thresholds calibrated on labels in Phase 3)."""
    return sum(cosine_value >= t for t in thresholds)


# --- Shortlist and pilot -------------------------------------------------------------------------


def needs_dmvma_clarification(data_conflicts: list[dict[str, Any]] | None) -> bool:
    """Records whose text references DMVMA itself (e.g. a DMVMA-run fund or a member-benefit
    listing). Kept with full provenance, but excluded from competitor selection, shortlists,
    pilots and evaluation sampling until a human clarifies them."""
    return any(c.get("field") == "self_reference" for c in data_conflicts or [])


def _scrapable(a: Assessment) -> bool:
    return bool(a.website) and not is_social_url(a.website)


def build_shortlist(assessments: Sequence[Assessment], cfg: RankingConfig
                    ) -> tuple[list[Assessment], list[Assessment]]:
    """Top-ranked orgs per tier quota (validation candidates) + high-ranked orgs lacking a URL."""
    ordered = sorted(assessments, key=lambda a: (-a.ranking_score, a.name))
    quotas = cfg.shortlist.quotas
    picked: list[Assessment] = []
    needs_url: list[Assessment] = []
    counts: Counter[str] = Counter()
    for a in ordered:
        if a.tier in quotas and counts[a.tier] < quotas[a.tier]:
            if cfg.shortlist.require_website and not _scrapable(a):
                needs_url.append(a)
                continue
            picked.append(a)
            counts[a.tier] += 1
    # Fill remaining slots by score from any eligible (non-commercial, relevant) tier.
    eligible = set(quotas) | {"potential_partner"}
    for a in ordered:
        if len(picked) >= cfg.shortlist.size:
            break
        if a.tier in eligible and _scrapable(a) and a not in picked:
            picked.append(a)
    return picked[: cfg.shortlist.size], needs_url


def select_pilot(shortlist: Sequence[Assessment], cfg: RankingConfig) -> list[Assessment]:
    pilot: list[Assessment] = []
    for tier, quota in cfg.pilot.quotas.items():
        pilot += [a for a in shortlist if a.tier == tier][:quota]
    return pilot


# --- Persistence ---------------------------------------------------------------------------------


def rank_organizations(
    session: Session,
    cfg: RankingConfig,
    reference_text: str,
    cosines: dict[str, float] | None = None,
) -> list[Assessment]:
    """Score every non-reference org, persist results, and keep manual tier overrides."""
    orgs = session.scalars(
        select(Organization).where(Organization.is_reference.is_(False))
        .order_by(Organization.normalized_name)
    ).all()
    features = [OrgFeatures.from_org(o) for o in orgs]
    keyword = keyword_scores(features, reference_text)
    scorer = RuleScorer(cfg)
    results = []
    for org, feat in zip(orgs, features, strict=True):
        a = scorer.assess(feat, (cosines or {}).get(feat.key))
        a.keyword_score = keyword[feat.key]
        if org.tier_source == "manual":
            a.tier, a.tier_reason = org.tier, "Manual override"
        else:
            if needs_dmvma_clarification(org.data_conflicts):
                a.tier, a.tier_reason = None, "Excluded pending clarification: references DMVMA"

            org.tier, org.tier_source = a.tier, ("auto" if a.tier else None)
        org.relevance_score = round(a.ranking_score, 4)
        org.relevance_coverage = round(a.coverage, 4)
        org.criterion_scores = a.criterion_json()
        org.relevance_explanation = a.explanation(cfg.version)
        org.ranking_version = cfg.version
        results.append(a)
    session.flush()
    return results
