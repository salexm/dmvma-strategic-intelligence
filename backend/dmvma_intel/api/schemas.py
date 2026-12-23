"""Response and request models. Responses are allow-lists: a database column reaches a client
only if it is named here. ``None`` always means "not known", never zero."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MAX_ID = 2**63 - 1  # PostgreSQL bigint

Role = Literal["admin", "reviewer", "viewer"]
Area = Literal["artist_access_development", "funding_resilience", "local_promotion_events",
               "wellness_accessibility", "digital_utility_trust", "marketing_outreach",
               "partnerships", "volunteer_sustainability"]
Tier = Literal["core_peer", "strategic_benchmark", "capability_analog", "potential_partner",
               "commercial_platform", "low_relevance"]
TierFilter = Tier | Literal["unclassified"]
GeoScope = Literal["dmv", "us_regional", "national", "international", "unknown"]
Level = Literal["low", "medium", "high"]
ReviewStatus = Literal["pending", "approved", "rejected"]
AiStatus = Literal["supported", "partial", "unsupported", "contradicted", "needs_review"]
EvidenceState = Literal["current", "stale"]
ResearchStatus = Literal["reviewed", "awaiting_review", "pages_collected", "manual_research",
                         "not_researched"]


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int


# --- Service ----------------------------------------------------------------------------------


class Health(BaseModel):
    status: Literal["ok"]


class Meta(BaseModel):
    mode: Literal["internal", "demo"]
    demo_notice: str | None
    demo_reset_minutes: int | None
    reviews_enabled: bool = Field(description="False in a read-only demo")


class Me(BaseModel):
    user_id: uuid.UUID
    email: str
    role: Role


# --- Benchmark --------------------------------------------------------------------------------


class PracticeSeen(BaseModel):
    practice: str
    label: str
    delivery: Literal["implemented", "historical", "unknown"]
    finding_ids: list[int]


class CapabilityCell(BaseModel):
    org_id: int
    org_name: str
    area: Area
    state: Literal["observed", "described", "historical", "unknown"]
    maturity: Literal["single_practice", "multiple_practices"] | None
    coverage: Literal["none", "limited", "moderate", "good"]
    confidence: Level | None
    evidence_units: int
    source_pages: int
    unreviewed_findings: int
    practices: list[PracticeSeen]
    caveats: list[str]
    finding_ids: list[int]
    rationale: str


class AreaSummary(BaseModel):
    area: Area
    label: str
    in_focus: bool
    sufficient: bool
    peers_with_evidence: int
    evidence_units: int
    reason: str


class Practice(BaseModel):
    practice: str
    label: str
    area: Area
    current_peers: list[str]
    other_peers: list[str]
    finding_ids: list[int]


class Benchmark(BaseModel):
    method_version: str
    areas: list[AreaSummary]
    cells: list[CapabilityCell]
    practices: list[Practice]
    notes: list[str]


class Term(BaseModel):
    value: str
    label: str
    meaning: str


class QualificationTag(BaseModel):
    tag: str
    caveat: str
    takes_refs: bool


class Methodology(BaseModel):
    method_version: str
    states: list[Term]
    maturity: list[Term]
    coverage: list[Term]
    confidence: list[Term]
    priority: list[Term]
    priority_weights: dict[str, float]
    area_minimum_organizations: int
    area_minimum_facts: int
    qualification_tags: list[QualificationTag]


# --- Findings ---------------------------------------------------------------------------------


class Metric(BaseModel):
    value: str
    description: str | None = None
    self_reported: bool | None = None


class PublishedFinding(BaseModel):
    """An approved finding with its limits applied: what every signed-in user may see."""

    id: int
    org_id: int
    org_name: str
    area: Area
    statement: str
    excerpt: str
    delivery: Literal["implemented", "historical", "under_development", "planned", "unknown"]
    caveats: list[str]
    metrics: list[Metric]
    source_url: str | None
    seen_on: datetime | None
    ai_status: AiStatus = Field(description="Automated check. Not independent verification.")


class ReviewQueueItem(BaseModel):
    id: int
    org_id: int
    org_name: str
    area: Area
    claim: str
    review_status: ReviewStatus
    ai_status: AiStatus
    evidence_state: EvidenceState
    review_priority: Literal["P1", "P2", "P3"]
    priority_reasons: list[str]
    flags: list[str]
    duplicate_kind: Literal["equivalent", "ambiguous"] | None
    reviewed_by: str | None
    reviewed_at: datetime | None


class ReviewEvent(BaseModel):
    decision: Literal["approved", "rejected"]
    previous_status: ReviewStatus
    reviewer: str
    reviewer_user_id: uuid.UUID | None
    note: str | None
    via: Literal["web", "csv"]
    at: datetime


class EvidenceExcerpt(BaseModel):
    id: int
    excerpt: str
    context_before: str
    context_after: str
    match_method: str
    passed_text_check: bool
    source_url: str | None
    page_title: str | None
    seen_on: datetime


class AiAssessment(BaseModel):
    evidence_id: int
    model: str
    verdict: Literal["supported", "partial", "unsupported", "uncertain"]
    overstates: bool
    status_mismatch: bool
    area_fits: bool | None
    rationale: str


class RelatedFinding(BaseModel):
    finding_id: int
    kind: Literal["equivalent", "possible_duplicate", "metric_conflict"]
    explanations: list[str]


class CitedBy(BaseModel):
    recommendation_id: int
    title: str
    review_status: ReviewStatus


class ReviewFinding(ReviewQueueItem):
    """Everything a reviewer needs to decide, exactly as stored."""

    content_hash: str
    category: str
    delivery_status: str
    excerpt: str
    uncertainty: str | None
    inferred: bool
    metrics: list[Metric]
    dates: list[str]
    source_url: str | None
    evidence: list[EvidenceExcerpt]
    assessments: list[AiAssessment]
    related: list[RelatedFinding]
    review_note: str | None
    approval_blocker: str | None
    used_in_benchmark: bool
    excluded_reason: str | None
    cited_by: list[CitedBy]
    history: list[ReviewEvent]


ContentHash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Comment = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000,
                                         pattern=r"^[^\x00]*$")]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Qualification(_Request):
    tag: Annotated[str, StringConstraints(pattern=r"^Q-[A-Z]+(-[A-Z]+)*$", max_length=40)]
    refs: list[Annotated[int, Field(ge=1, le=MAX_ID)]] = Field(default_factory=list, max_length=20)


class _Decision(_Request):
    decision: Literal["approve", "reject"]
    content_hash: ContentHash = Field(description="From the item you reviewed. If the content "
                                                  "has changed since, the decision is refused.")
    expected_status: ReviewStatus = Field(description="The review status you saw. If someone "
                                                      "else decided first, yours is refused.")
    comment: Comment | None = None


class FindingDecision(_Decision):
    qualifications: list[Qualification] = Field(default_factory=list, max_length=9)
    reason: Literal["not_supported_by_source", "outdated", "duplicate", "wrong_area",
                    "misleading", "out_of_scope", "other"] | None = Field(
        default=None, description="Required when rejecting")


class RecommendationDecision(_Decision):
    pass


class AffectedRecommendation(BaseModel):
    recommendation_id: int
    title: str
    review_status: ReviewStatus
    stale_reasons: list[str]


class FindingDecisionResult(BaseModel):
    applied: bool = Field(description="False if this exact decision was already on record")
    finding: ReviewFinding
    affected_recommendations: list[AffectedRecommendation]


# --- Recommendations --------------------------------------------------------------------------


class Citation(BaseModel):
    finding_id: int
    org_id: int
    org_name: str
    statement: str
    caveats: list[str]
    source_url: str | None
    seen_on: date


class RecommendationSummary(BaseModel):
    id: int
    key: str
    version: int
    title: str
    summary: str
    area: Area
    area_label: str
    action: Literal["adopt", "pilot", "partner", "monitor", "avoid"]
    priority: Level
    confidence: Level
    evidence_strength: Literal["strong", "moderate", "limited"]
    effort: Level
    review_status: ReviewStatus
    evidence_state: EvidenceState = Field(description="Re-checked on every request")
    published: bool = Field(description="Approved for this exact content, with current evidence")
    organizations: list[str]
    finding_ids: list[int]


class Need(BaseModel):
    text: str
    kind: Literal["constraint", "hypothesis", "capability"]
    status: str


class Step(BaseModel):
    phase: Literal["30", "60", "90"]
    text: str


class Rating(BaseModel):
    criterion: Literal["alignment", "evidence", "feasibility", "resources"]
    label: str
    rating: int
    weight: float
    reason: str


class PriorityExplanation(BaseModel):
    score: float
    ratings: list[Rating]
    held_down_by: list[str]
    stable: bool
    other_levels: list[Level]
    note: str


class RecommendationDetail(RecommendationSummary):
    relevance: str
    needs: list[Need]
    overlap: str
    possible_benefits: list[str] = Field(description="Hypotheses to test, not promises")
    steps: list[Step]
    timeline: str
    resources: str
    risks: list[str]
    dependencies: list[str]
    kpis: list[str]
    limitations: list[str]
    confidence_reason: str
    priority_explanation: PriorityExplanation
    citations: list[Citation]
    decision_notice: str
    # Reviewers only; None for viewers.
    content_hash: str | None
    stale_reasons: list[str] | None
    history: list[ReviewEvent] | None


class RecommendationDecisionResult(BaseModel):
    applied: bool
    recommendation: RecommendationDetail


class RoadmapEntry(BaseModel):
    recommendation_id: int
    title: str
    area_label: str
    priority: Level
    review_status: ReviewStatus
    timeline: str
    steps: list[Step]


class Roadmap(BaseModel):
    scope: Literal["published", "draft"]
    notice: str
    active: list[RoadmapEntry]
    next_up: list[RoadmapEntry]
    waiting: list[RoadmapEntry]


# --- Organizations ----------------------------------------------------------------------------


class OrganizationSummary(BaseModel):
    id: int
    name: str
    website: str | None
    location: str | None
    geo_scope: GeoScope
    org_type: str | None
    tier: Tier | None
    rank: int | None = Field(description="Relevance to DMVMA's model, not quality")
    relevance_score: float | None
    relevance_coverage: float | None
    shortlisted: bool
    operating_status: Literal["active", "historical", "unverified", "unknown"]
    research_status: ResearchStatus
    pages_collected: int
    findings_collected: int
    findings_approved: int
    last_seen: datetime | None


class RankingCriterion(BaseModel):
    criterion: str
    score: float | None
    weight: float
    evidence: list[str]
    note: str | None


class SourcePageOut(BaseModel):
    url: str | None
    page_type: str | None
    status: str | None
    excluded_reason: str | None
    last_seen: datetime | None


class OrganizationProfile(OrganizationSummary):
    aliases: list[str]
    mission: str | None
    audience: str | None
    programs: str | None
    ranking_version: str | None
    tier_reason: str | None
    criteria: list[RankingCriterion]
    capabilities: list[CapabilityCell]
    findings: list[PublishedFinding]
    pages: list[SourcePageOut]
    notes: list[str]


# --- Overview ---------------------------------------------------------------------------------


class Count(BaseModel):
    value: str
    count: int


class OrganizationStats(BaseModel):
    total: int
    shortlisted: int
    with_pages: int
    with_findings: int
    by_tier: list[Count]
    by_research_status: list[Count] = Field(description="Every status, including zeros")


class EvidenceStats(BaseModel):
    collected: int
    approved: int
    rejected: int
    awaiting_review: int
    usable: int = Field(description="Approved findings that pass every evidence check")
    independent_facts: int


class RecommendationStats(BaseModel):
    published: int
    published_by_priority: list[Count]
    # Reviewers only; None for viewers, so drafts are not revealed even as a number.
    awaiting_review: int | None
    approved_but_stale: int | None
    rejected: int | None


class Overview(BaseModel):
    organizations: OrganizationStats
    evidence: EvidenceStats
    areas: list[AreaSummary]
    recommendations: RecommendationStats
    priorities: list[RecommendationSummary]
    latest_page_seen: datetime | None
    limitations: list[str]


# --- Research operations -----------------------------------------------------------------------


class UsageTotals(BaseModel):
    requests: int
    failed: int
    cache_hits: int
    firecrawl_credits: float
    openai_tokens_in: int
    openai_tokens_out: int
    openai_estimated_usd: float


class ResearchRun(BaseModel):
    id: int
    kind: str
    status: str
    dry_run: bool
    started_at: datetime
    finished_at: datetime | None
    error: str | None
    caps: dict[str, float | None]
    counts: dict[str, float]
    usage: UsageTotals


class UsageLine(BaseModel):
    provider: Literal["firecrawl", "openai"]
    operation: str
    model: str | None
    usage: UsageTotals


class Usage(BaseModel):
    total: UsageTotals
    lines: list[UsageLine]
    cache_hit_rate: float | None
    notes: list[str]


class OrganizationFreshness(BaseModel):
    org_id: int
    org_name: str
    pages: int
    oldest_seen: datetime
    latest_seen: datetime
    fresh: bool


class Freshness(BaseModel):
    fresh_days: float
    organizations: list[OrganizationFreshness]
    stale_findings: int


# --- Administration and demo -------------------------------------------------------------------


class UserAccess(BaseModel):
    user_id: uuid.UUID
    email: str
    role: Role
    updated_at: datetime


class RoleChange(_Request):
    role: Role


class RoleEvent(BaseModel):
    actor_user_id: uuid.UUID | None
    target_email: str
    old_role: Role | None
    new_role: Role | None
    at: datetime


class DemoSessionRequest(_Request):
    role: Literal["viewer", "reviewer"]


class DemoSession(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    role: Literal["viewer", "reviewer"]
