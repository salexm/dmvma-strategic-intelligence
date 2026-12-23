"""SQLAlchemy ORM models — the MVP schema (Phase 3 added site_maps, chunk_embeddings and
ranking_results; Phase 4 added extractions, finding_evidence, finding_assessments,
finding_reviews and finding_links; Phase 5 replaced the unused benchmark_scores placeholder
with capability_assessments and added recommendation_reviews; Phase 6 added the reviewer role,
reviewer identities, user_role_events and app_environment).

Design notes:
- Status vocabularies that are stable (verification, review, tiers, actions) are
  enforced with CHECK constraints. Evolving vocabularies (finding categories) are
  validated in Pydantic only, so extending them never needs a migration.
- Columns marked INTERNAL hold confidential inventory content. They must never be
  sent to external AI services unless the external-processing gate is authorized.
- A naming convention gives every constraint a stable name, so Alembic migrations
  are deterministic across environments.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# --- Controlled vocabularies -------------------------------------------------------

TIERS = (
    "core_peer",
    "strategic_benchmark",
    "capability_analog",
    "potential_partner",
    "commercial_platform",
    "low_relevance",
)
TIER_SOURCES = ("auto", "manual")
GEO_SCOPES = ("dmv", "us_regional", "national", "international", "unknown")
CAPABILITY_AREAS = (
    "artist_access_development",
    "funding_resilience",
    "local_promotion_events",
    "wellness_accessibility",
    "digital_utility_trust",
    "marketing_outreach",
    "partnerships",
    "volunteer_sustainability",
)
# "unknown" (Phase 4): the source does not say whether the activity is delivered. It is
# never silently turned into "implemented".
IMPL_STATUSES = ("implemented", "historical", "under_development", "planned", "unverified",
                 "unknown")
AUTO_STATUSES = ("supported", "partial", "unsupported", "contradicted", "needs_review")
REVIEW_STATUSES = ("pending", "approved", "rejected")
RUN_KINDS = (
    "shortlist_validation",
    "embedding",
    "research",
    "extraction",
    "verification",
    "recommendation",
    "monitoring",
)
RUN_STATUSES = ("pending", "running", "succeeded", "partial", "failed", "stopped_budget")
PROVIDERS = ("firecrawl", "openai")
# Outcome of the most recent fetch attempt for a page.
FETCH_STATUSES = (
    "ok",                 # content stored (new, changed or unchanged)
    "empty",              # fetched but no usable text
    "not_found",          # target returned 404/410
    "blocked",            # target returned 401/403/429 (access restricted; not retried)
    "http_error",         # other target error status
    "robots_disallowed",  # robots.txt forbids it: never requested
    "error",              # provider/network failure after bounded retries
)
ACTIONS = ("adopt", "pilot", "partner", "monitor", "avoid")
LEVELS = ("low", "medium", "high")
EVIDENCE_STRENGTHS = ("strong", "moderate", "limited")
# Phase 5. What approved evidence shows about one org in one area. "unknown" = no eligible
# evidence: never a zero and never read as "does not do this".
CAPABILITY_STATES = ("observed", "described", "historical", "unknown")
# Breadth of publicly described practices, NOT quality or effectiveness (NULL = not known).
MATURITY_LEVELS = ("single_practice", "multiple_practices")
COVERAGE_LEVELS = ("none", "limited", "moderate", "good")
INACTIVE_REASONS = ("superseded", "removed_from_playbook")
# Phase 6. Each role includes the ones after it: admin > reviewer > viewer.
ROLES = ("admin", "reviewer", "viewer")
# Which data a database holds. The API refuses to start if it does not match its own mode.
ENVIRONMENTS = ("internal", "demo")
# --- Phase 4: extraction + evidence verification -------------------------------------------
# How a finding's excerpt was located in the stored source text (Stage A, deterministic).
MATCH_METHODS = ("exact", "normalized", "fuzzy", "not_found")
# current = backed by the latest snapshot of a non-excluded page; stale = source changed.
EVIDENCE_STATES = ("current", "stale")
EXTRACTION_STATUSES = ("succeeded", "refused", "truncated", "invalid", "filtered")
# Stage B (AI evidence assessment). "uncertain" maps to auto_status needs_review.
VERDICTS = ("supported", "partial", "unsupported", "uncertain")
REVIEW_DECISIONS = ("approved", "rejected")
# Derived relations between findings (recomputed deterministically; findings never merged).
LINK_KINDS = ("equivalent", "possible_duplicate", "metric_conflict")
DUP_KINDS = ("equivalent", "ambiguous")
# Whether the organization still operates (human-verified where possible; NOT inferred from
# a failed scrape). "historical" = dissolved/merged; kept for provenance, not a live peer.
OPERATING_STATUSES = ("active", "historical", "unverified", "unknown")
# automated = web research allowed; manual = a human researches it (site blocked, gone, or
# not representative). Automated research never targets manual records.
RESEARCH_MODES = ("automated", "manual")


def check_in(column: str, values: tuple[str, ...]) -> CheckConstraint:
    allowed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=f"{column}_valid")


NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# --- Organizations & ranking ---------------------------------------------------------


class Organization(Timestamps, Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    canonical_name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(String(300), unique=True)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    website_url: Mapped[str | None] = mapped_column(Text)
    website_domain: Mapped[str | None] = mapped_column(String(255), index=True)
    location_raw: Mapped[str | None] = mapped_column(Text)
    geo_scope: Mapped[str] = mapped_column(String(20), server_default="unknown")
    org_type: Mapped[str | None] = mapped_column(Text)
    mission: Mapped[str | None] = mapped_column(Text)
    audience: Mapped[str | None] = mapped_column(Text)
    programs: Mapped[str | None] = mapped_column(Text)
    inventory_category: Mapped[str | None] = mapped_column(String(80))
    inventory_classification: Mapped[str | None] = mapped_column(String(40))
    # INTERNAL: raw workbook row and source-evidence rows (provenance).
    inventory_row: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    source_records: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    # Conflicting values kept visible rather than silently resolved.
    data_conflicts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    # Website / legal status / activity checks, each with source + date.
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    # Current relevance assessment (0–3 scale; coverage 0–1; unknown criteria = null).
    relevance_score: Mapped[float | None] = mapped_column(Float)
    relevance_coverage: Mapped[float | None] = mapped_column(Float)
    criterion_scores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    relevance_explanation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ranking_version: Mapped[str | None] = mapped_column(String(40))
    tier: Mapped[str | None] = mapped_column(String(40), index=True)
    tier_source: Mapped[str | None] = mapped_column(String(10))

    is_pilot: Mapped[bool] = mapped_column(Boolean, server_default="false")
    # Set by `rank` (Stage-A validation shortlist); research run A targets these orgs.
    is_shortlisted: Mapped[bool] = mapped_column(Boolean, server_default="false")
    operating_status: Mapped[str] = mapped_column(String(20), server_default="unknown")
    research_mode: Mapped[str] = mapped_column(String(20), server_default="automated")
    is_reference: Mapped[bool] = mapped_column(Boolean, server_default="false")  # DMVMA itself

    __table_args__ = (
        check_in("geo_scope", GEO_SCOPES),
        check_in("operating_status", OPERATING_STATUSES),
        check_in("research_mode", RESEARCH_MODES),
        check_in("tier", TIERS),
        check_in("tier_source", TIER_SOURCES),
        CheckConstraint("relevance_score BETWEEN 0 AND 3", name="relevance_score_range"),
        CheckConstraint("relevance_coverage BETWEEN 0 AND 1", name="relevance_coverage_range"),
    )


class OrgEmbedding(Base):
    __tablename__ = "org_embeddings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    # What text was embedded, e.g. "public_web_profile". Records data origin for the gate.
    source: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(80))
    text_hash: Mapped[str] = mapped_column(String(64))
    dims: Mapped[int] = mapped_column(Integer)
    vector: Mapped[list[float]] = mapped_column(ARRAY(REAL))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Provenance: which stored snapshots (public pages) and how many chunks fed the vector.
    snapshot_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default="{}")
    chunk_count: Mapped[int] = mapped_column(Integer, server_default="0")
    prep_version: Mapped[str | None] = mapped_column(String(20))

    __table_args__ = (UniqueConstraint("org_id", "source", "model", "text_hash"),)


class ChunkEmbedding(Base):
    """Content-addressed embedding cache: one vector per (chunk text hash, model, prep).

    Unchanged text is never embedded twice, across organizations, pages and runs.
    """

    __tablename__ = "chunk_embeddings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chunk_hash: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(80))
    prep_version: Mapped[str] = mapped_column(String(20))
    dims: Mapped[int] = mapped_column(Integer)
    vector: Mapped[list[float]] = mapped_column(ARRAY(REAL))
    est_tokens: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("research_runs.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (UniqueConstraint("chunk_hash", "model", "prep_version"),)


class RankingResult(Base):
    """Versioned ranking outputs (e.g. Stage-B hybrid), kept side by side with the Stage-A
    rules-v2 assessment on ``organizations`` so methods can be compared against labels."""

    __tablename__ = "ranking_results"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    version: Mapped[str] = mapped_column(String(40))
    method: Mapped[str] = mapped_column(String(20))
    # Hybrid score; NULL for rule-only rows (no comparable semantic evidence), so scores
    # from different methods are never presented as equivalent.
    score: Mapped[float | None] = mapped_column(Float)
    rule_score: Mapped[float | None] = mapped_column(Float)  # Stage-A rules score, unchanged
    raw_score: Mapped[float | None] = mapped_column(Float)
    coverage: Mapped[float] = mapped_column(Float)
    semantic_cosine: Mapped[float | None] = mapped_column(Float)  # NULL = no public web text
    # Research evidence, reported separately from relevance (never folded into the score).
    research_coverage: Mapped[float | None] = mapped_column(Float)
    research_flags: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    tier: Mapped[str | None] = mapped_column(String(40))
    criterion_scores: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    explanation: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("org_id", "version"),
        check_in("tier", TIERS),
        CheckConstraint("score BETWEEN 0 AND 3", name="score_range"),
        CheckConstraint("coverage BETWEEN 0 AND 1", name="coverage_range"),
    )


# --- Research runs, pages, snapshots ---------------------------------------------------


class ResearchRun(Base):
    __tablename__ = "research_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), server_default="pending", index=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, server_default="false")
    triggered_by: Mapped[str | None] = mapped_column(String(120))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    caps: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    counts: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (check_in("kind", RUN_KINDS), check_in("status", RUN_STATUSES))


class SiteMap(Base):
    """Result of one Firecrawl map call per (org, distinct link set).

    An identical result only refreshes ``last_seen_at``, so history records real changes in
    a site's structure without duplicate rows.
    """

    __tablename__ = "site_maps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("research_runs.id", ondelete="SET NULL"))
    root_url: Mapped[str] = mapped_column(Text)
    links: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    link_count: Mapped[int] = mapped_column(Integer)
    links_hash: Mapped[str] = mapped_column(String(64))
    # Map `limit` requested; a result that filled it may be truncated (cache key input).
    request_limit: Mapped[int | None] = mapped_column(Integer)
    mapped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (UniqueConstraint("org_id", "links_hash"),)


class SourcePage(Base):
    __tablename__ = "source_pages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(Text)
    normalized_url: Mapped[str] = mapped_column(Text)
    page_type: Mapped[str | None] = mapped_column(String(40))
    discovered_via: Mapped[str] = mapped_column(String(20))  # map | search | inventory | manual
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_scraped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Latest deterministic page-selection decision (rank 1 = homepage) and its explanation.
    selection_rank: Mapped[int | None] = mapped_column(SmallInteger)
    selection_score: Mapped[float | None] = mapped_column(Float)
    selection_reason: Mapped[str | None] = mapped_column(Text)
    # Most recent fetch attempt (successful or not).
    fetch_status: Mapped[str | None] = mapped_column(String(20))
    # Set when stored content must not be used as evidence (off-site redirect, parked or
    # placeholder page, owner exclusion). The snapshot itself is always preserved.
    excluded_reason: Mapped[str | None] = mapped_column(String(200))
    fetch_error: Mapped[str | None] = mapped_column(String(200))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("org_id", "normalized_url"),
        check_in("fetch_status", FETCH_STATUSES),
    )


class ContentSnapshot(Base):
    __tablename__ = "content_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    page_id: Mapped[int] = mapped_column(ForeignKey("source_pages.id", ondelete="CASCADE"))
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("research_runs.id", ondelete="SET NULL")
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    content_hash: Mapped[str] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(Text)
    published_date: Mapped[date | None] = mapped_column(Date)
    markdown: Mapped[str] = mapped_column(Text)  # UNTRUSTED scraped text: data, never instructions
    char_count: Mapped[int] = mapped_column(Integer)
    # fetched_at = first time this exact content was seen; last_seen_at = latest confirmation.
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    source_url: Mapped[str | None] = mapped_column(Text)  # final URL reported by the scraper
    page_metadata: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")

    __table_args__ = (UniqueConstraint("page_id", "content_hash"),)


# --- Findings (claim + evidence + verification + review) ----------------------------------


class Finding(Timestamps, Base):
    __tablename__ = "findings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    # RESTRICT: a snapshot backing a finding cannot be deleted out from under it.
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("content_snapshots.id", ondelete="RESTRICT")
    )
    run_id: Mapped[int | None] = mapped_column(ForeignKey("research_runs.id", ondelete="SET NULL"))

    category: Mapped[str] = mapped_column(String(60))
    claim: Mapped[str] = mapped_column(Text)
    impl_status: Mapped[str] = mapped_column(String(20))
    is_inferred: Mapped[bool] = mapped_column(Boolean, server_default="false")
    publication_date: Mapped[date | None] = mapped_column(Date)
    uncertainty: Mapped[str | None] = mapped_column(Text)

    # Evidence (one excerpt per finding in the MVP).
    excerpt: Mapped[str] = mapped_column(Text)
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    match_score: Mapped[float | None] = mapped_column(Float)

    # Automated checks (deterministic match + LLM judge). NOT independent verification.
    auto_status: Mapped[str] = mapped_column(String(20), server_default="needs_review")
    judge_rationale: Mapped[str | None] = mapped_column(Text)
    judge_model: Mapped[str | None] = mapped_column(String(80))

    # Human review — the only status that makes a finding eligible for publication.
    review_status: Mapped[str] = mapped_column(String(20), server_default="pending")
    reviewed_by: Mapped[str | None] = mapped_column(String(120))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)

    extraction_model: Mapped[str] = mapped_column(String(80))
    prompt_version: Mapped[str] = mapped_column(String(40))
    claim_hash: Mapped[str] = mapped_column(String(64))

    # Phase 4. The columns above hold the PRIMARY evidence; finding_evidence keeps every
    # independent source (deduplicated claims keep all their supporting excerpts).
    capability_area: Mapped[str] = mapped_column(String(40))
    schema_version: Mapped[str | None] = mapped_column(String(40))
    source_url: Mapped[str | None] = mapped_column(Text)
    metrics: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    date_mentions: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    flags: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    match_method: Mapped[str | None] = mapped_column(String(20))
    # Stage A passed: excerpt found verbatim (exact/normalized) and no blocking flag (e.g. a
    # number in the claim that the excerpt does not contain). Required for "supported".
    stage_a_passed: Mapped[bool] = mapped_column(Boolean, server_default="false")
    evidence_state: Mapped[str] = mapped_column(String(10), server_default="current")
    judge_prompt_version: Mapped[str | None] = mapped_column(String(40))
    assessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Near-duplicate group (id of the group's lowest finding id) and its kind. Grouping is
    # for review and assessment reuse only: every finding keeps its own wording/evidence.
    dup_group: Mapped[int | None] = mapped_column(BigInteger)
    dup_kind: Mapped[str | None] = mapped_column(String(20))

    __table_args__ = (
        UniqueConstraint("org_id", "claim_hash"),
        check_in("impl_status", IMPL_STATUSES),
        check_in("auto_status", AUTO_STATUSES),
        check_in("review_status", REVIEW_STATUSES),
        check_in("capability_area", CAPABILITY_AREAS),
        check_in("match_method", MATCH_METHODS),
        check_in("evidence_state", EVIDENCE_STATES),
        check_in("dup_kind", DUP_KINDS),
        # Defense in depth: the AI judge can never make a finding "supported" whose excerpt
        # failed deterministic validation.
        CheckConstraint("auto_status <> 'supported' OR stage_a_passed",
                        name="supported_requires_stage_a"),
        CheckConstraint("char_end IS NULL OR char_end >= char_start", name="char_range"),
        CheckConstraint("match_score BETWEEN 0 AND 1", name="match_score_range"),
        Index("ix_findings_org_category", "org_id", "category"),
        Index("ix_findings_auto_status", "auto_status"),
        Index("ix_findings_review_status", "review_status"),
    )


class Extraction(Base):
    """One structured-extraction call per (snapshot chunk, model, prompt, schema, text
    version): the cache key. A succeeded row is reused instead of paying again."""

    __tablename__ = "extractions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("content_snapshots.id", ondelete="RESTRICT"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("research_runs.id", ondelete="SET NULL"))
    chunk_index: Mapped[int] = mapped_column(SmallInteger)
    chunk_count: Mapped[int] = mapped_column(SmallInteger)
    text_hash: Mapped[str] = mapped_column(String(64))  # hash of the exact text sent
    text_version: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(80))
    prompt_version: Mapped[str] = mapped_column(String(40))
    schema_version: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20))
    error: Mapped[str | None] = mapped_column(String(200))
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # validated model output
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    est_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("snapshot_id", "chunk_index", "text_hash", "model", "prompt_version",
                         "schema_version"),
        check_in("status", EXTRACTION_STATUSES),
    )


class FindingEvidence(Base):
    """Every excerpt supporting a finding, with its exact location in the stored source."""

    __tablename__ = "finding_evidence"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    finding_id: Mapped[int] = mapped_column(ForeignKey("findings.id", ondelete="CASCADE"))
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("content_snapshots.id", ondelete="RESTRICT"))
    extraction_id: Mapped[int | None] = mapped_column(
        ForeignKey("extractions.id", ondelete="SET NULL"))
    excerpt: Mapped[str] = mapped_column(Text)  # as returned by the model
    excerpt_hash: Mapped[str] = mapped_column(String(64))
    source_span: Mapped[str | None] = mapped_column(Text)  # the actual source text matched
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    match_method: Mapped[str] = mapped_column(String(20))
    match_score: Mapped[float | None] = mapped_column(Float)
    # Stage A for THIS excerpt: verbatim match and no blocking flag. Only passing evidence is
    # sent to the AI judge.
    stage_a_passed: Mapped[bool] = mapped_column(Boolean, server_default="false")
    flags: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    text_version: Mapped[str] = mapped_column(String(40))
    source_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("finding_id", "snapshot_id", "excerpt_hash"),
        check_in("match_method", MATCH_METHODS),
        CheckConstraint("char_end IS NULL OR char_end >= char_start", name="char_range"),
        CheckConstraint("match_score BETWEEN 0 AND 1", name="match_score_range"),
    )


class FindingAssessment(Base):
    """Stage B: AI evidence assessment of one evidence row (cached per model + prompt)."""

    __tablename__ = "finding_assessments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    finding_id: Mapped[int] = mapped_column(ForeignKey("findings.id", ondelete="CASCADE"))
    evidence_id: Mapped[int] = mapped_column(
        ForeignKey("finding_evidence.id", ondelete="CASCADE"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("research_runs.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(80))
    prompt_version: Mapped[str] = mapped_column(String(40))
    verdict: Mapped[str] = mapped_column(String(20))
    overstates: Mapped[bool] = mapped_column(Boolean, server_default="false")
    status_mismatch: Mapped[bool] = mapped_column(Boolean, server_default="false")
    # Judge's view of whether the claim belongs in its capability area (None = not asked).
    area_fits: Mapped[bool | None] = mapped_column(Boolean)
    rationale: Mapped[str] = mapped_column(Text)
    # Set when this verdict was copied from an equivalent finding's identical evidence.
    reused_from_id: Mapped[int | None] = mapped_column(
        ForeignKey("finding_assessments.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("evidence_id", "model", "prompt_version"),
        check_in("verdict", VERDICTS),
    )


class FindingLink(Base):
    """Derived, reviewable relation between two findings of one organization: equivalent
    claim, possible duplicate, or potentially conflicting metric. ``detail`` keeps the
    reasons (e.g. different reporting periods). Recomputed by ``consolidation``."""

    __tablename__ = "finding_links"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    finding_id: Mapped[int] = mapped_column(ForeignKey("findings.id", ondelete="CASCADE"))
    other_id: Mapped[int] = mapped_column(ForeignKey("findings.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(30))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("finding_id", "other_id", "kind"),
        check_in("kind", LINK_KINDS),
        CheckConstraint("finding_id < other_id", name="ordered_pair"),
    )


class FindingReview(Base):
    """Append-only human review history (web app or CSV round-trip). findings.review_status
    mirrors the latest decision."""

    __tablename__ = "finding_reviews"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    finding_id: Mapped[int] = mapped_column(ForeignKey("findings.id", ondelete="CASCADE"))
    decision: Mapped[str] = mapped_column(String(20))
    previous_status: Mapped[str] = mapped_column(String(20))
    reviewer: Mapped[str] = mapped_column(String(120))
    note: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))  # what exactly was reviewed
    source_file: Mapped[str | None] = mapped_column(String(300))  # CSV file, or "web"
    # Authenticated user who decided (NULL only for CSV imports, which have no login).
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reviewed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        check_in("decision", REVIEW_DECISIONS),
        Index("ix_finding_reviews_finding_id", "finding_id"),
    )


# --- Benchmarking & recommendations ----------------------------------------------------------


class CapabilityAssessment(Base):
    """What approved evidence shows about one organization in one capability area.

    State, maturity (breadth), coverage and confidence are separate on purpose, and none of
    them measures effectiveness. Derived data: recomputed by ``benchmark``."""

    __tablename__ = "capability_assessments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    capability_area: Mapped[str] = mapped_column(String(40))
    method_version: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(20))
    maturity: Mapped[str | None] = mapped_column(String(20))  # NULL = not known, never 0
    coverage: Mapped[str] = mapped_column(String(10))
    confidence: Mapped[str | None] = mapped_column(String(10))
    evidence_units: Mapped[int] = mapped_column(Integer)  # duplicates counted once
    source_pages: Mapped[int] = mapped_column(Integer)
    unreviewed_findings: Mapped[int] = mapped_column(Integer)
    # [{practice, label, delivery, finding_ids}]
    practices: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    caveats: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    finding_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default="{}")
    rationale: Mapped[str] = mapped_column(Text)
    input_hash: Mapped[str] = mapped_column(String(64))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("org_id", "capability_area", "method_version"),
        check_in("capability_area", CAPABILITY_AREAS),
        check_in("state", CAPABILITY_STATES),
        check_in("maturity", MATURITY_LEVELS),
        check_in("coverage", COVERAGE_LEVELS),
        check_in("confidence", LEVELS),
        # Unknown stays unknown: no maturity, no confidence, no coverage.
        CheckConstraint("(state = 'unknown') = (coverage = 'none')", name="unknown_no_coverage"),
        CheckConstraint("(state = 'unknown') = (confidence IS NULL)",
                        name="unknown_no_confidence"),
        CheckConstraint("maturity IS NULL OR state = 'observed'",
                        name="maturity_needs_observed"),
    )


class Recommendation(Base):
    """One version of one recommendation. A changed input creates a new pending version; the
    old one is kept (``is_current`` false) with its review history. Text columns marked
    INTERNAL reflect the confidential baseline and must never be sent to external models."""

    __tablename__ = "recommendations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    key: Mapped[str] = mapped_column(String(80))
    version: Mapped[int] = mapped_column(Integer)
    is_current: Mapped[bool] = mapped_column(Boolean, server_default="true")
    inactive_reason: Mapped[str | None] = mapped_column(String(30))

    title: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str] = mapped_column(Text)  # INTERNAL
    category: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(10))
    relevance_to_dmvma: Mapped[str] = mapped_column(Text)  # INTERNAL
    # INTERNAL: [{kind, text, status}] resolved from the approved DMVMA profile.
    dmvma_needs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    dmvma_overlap_note: Mapped[str] = mapped_column(Text)  # INTERNAL "already have this?"
    benefit_hypotheses: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    timeline: Mapped[str] = mapped_column(Text)
    resources: Mapped[str] = mapped_column(Text)
    risks: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    dependencies: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    kpis: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    evidence_limitations: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")

    effort: Mapped[str] = mapped_column(String(10))
    priority: Mapped[str] = mapped_column(String(10))
    # Criterion ratings, weights, reasons and caps: a structured judgement, not a probability.
    priority_detail: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    evidence_strength: Mapped[str] = mapped_column(String(10))
    confidence: Mapped[str] = mapped_column(String(10))
    confidence_reason: Mapped[str] = mapped_column(Text)

    evidence_state: Mapped[str] = mapped_column(String(10), server_default="current")
    stale_reasons: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")

    review_status: Mapped[str] = mapped_column(String(20), server_default="pending", index=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(120))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)

    generator: Mapped[str] = mapped_column(String(40))  # e.g. curated_playbook (no LLM call)
    method_version: Mapped[str] = mapped_column(String(40))
    playbook_version: Mapped[str] = mapped_column(String(40))
    input_hash: Mapped[str] = mapped_column(String(64))
    contains_internal_context: Mapped[bool] = mapped_column(Boolean, server_default="true")
    run_id: Mapped[int | None] = mapped_column(ForeignKey("research_runs.id", ondelete="SET NULL"))
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("key", "version"),
        Index("uq_recommendations_current_key", "key", unique=True,
              postgresql_where=text("is_current")),
        check_in("category", CAPABILITY_AREAS),
        check_in("action", ACTIONS),
        check_in("effort", LEVELS),
        check_in("priority", LEVELS),
        check_in("evidence_strength", EVIDENCE_STRENGTHS),
        check_in("confidence", LEVELS),
        check_in("evidence_state", EVIDENCE_STATES),
        check_in("review_status", REVIEW_STATUSES),
        check_in("inactive_reason", INACTIVE_REASONS),
        CheckConstraint("is_current = (inactive_reason IS NULL)", name="inactive_has_reason"),
        CheckConstraint("review_status = 'pending' OR (reviewed_by IS NOT NULL AND "
                        "reviewed_at IS NOT NULL)", name="decision_needs_reviewer"),
    )


class RecommendationFinding(Base):
    """A citation, with a snapshot of exactly what was approved when it was cited."""

    __tablename__ = "recommendation_findings"

    recommendation_id: Mapped[int] = mapped_column(
        ForeignKey("recommendations.id", ondelete="CASCADE"), primary_key=True
    )
    finding_id: Mapped[int] = mapped_column(
        ForeignKey("findings.id", ondelete="RESTRICT"), primary_key=True
    )
    finding_hash: Mapped[str] = mapped_column(String(64))  # review.content_hash at generation
    review_id: Mapped[int] = mapped_column(
        ForeignKey("finding_reviews.id", ondelete="RESTRICT"))
    tags: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    practices: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")


class RecommendationReview(Base):
    """Append-only human review history of recommendations."""

    __tablename__ = "recommendation_reviews"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    recommendation_id: Mapped[int] = mapped_column(
        ForeignKey("recommendations.id", ondelete="RESTRICT"), index=True)
    decision: Mapped[str] = mapped_column(String(20))
    previous_status: Mapped[str] = mapped_column(String(20))
    reviewer: Mapped[str] = mapped_column(String(120))
    note: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    source_file: Mapped[str | None] = mapped_column(String(300))
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (check_in("decision", REVIEW_DECISIONS),)


# --- Cost accounting & access control ----------------------------------------------------------


class UsageRecord(Base):
    __tablename__ = "usage_records"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("research_runs.id", ondelete="SET NULL"), index=True
    )
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id", ondelete="SET NULL"))
    target: Mapped[str | None] = mapped_column(Text)  # public URL (never request bodies)
    attempt: Mapped[int | None] = mapped_column(SmallInteger)
    error: Mapped[str | None] = mapped_column(String(120))
    provider: Mapped[str] = mapped_column(String(20))
    operation: Mapped[str] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(80))
    credits: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    est_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default="0")
    cache_hit: Mapped[bool] = mapped_column(Boolean, server_default="false")
    dry_run: Mapped[bool] = mapped_column(Boolean, server_default="false")
    succeeded: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (check_in("provider", PROVIDERS),)


class UserRole(Timestamps, Base):
    __tablename__ = "user_roles"

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)  # Supabase id
    email: Mapped[str] = mapped_column(String(320), unique=True)
    role: Mapped[str] = mapped_column(String(10), server_default="viewer")

    __table_args__ = (check_in("role", ROLES),)


class UserRoleEvent(Base):
    """Append-only history of access changes: who gave or removed which role."""

    __tablename__ = "user_role_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # NULL = CLI
    target_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    target_email: Mapped[str] = mapped_column(String(320))
    old_role: Mapped[str | None] = mapped_column(String(10))  # NULL = had no access
    new_role: Mapped[str | None] = mapped_column(String(10))  # NULL = access removed
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (check_in("old_role", ROLES), check_in("new_role", ROLES))


class AppEnvironment(Base):
    """Exactly one row saying whether this database holds internal or demo data."""

    __tablename__ = "app_environment"

    singleton: Mapped[bool] = mapped_column(Boolean, primary_key=True, server_default="true")
    mode: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (check_in("mode", ENVIRONMENTS),
                      CheckConstraint("singleton", name="one_row"))
