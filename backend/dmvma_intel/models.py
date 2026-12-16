"""SQLAlchemy ORM models — the MVP schema (11 tables).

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
IMPL_STATUSES = ("implemented", "historical", "under_development", "planned", "unverified")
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
ACTIONS = ("adopt", "pilot", "partner", "monitor", "avoid")
LEVELS = ("low", "medium", "high")
EVIDENCE_STRENGTHS = ("strong", "moderate", "limited")
EVIDENCE_QUALITIES = ("none", "low", "medium", "high")
ROLES = ("admin", "viewer")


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
    is_reference: Mapped[bool] = mapped_column(Boolean, server_default="false")  # DMVMA itself

    __table_args__ = (
        check_in("geo_scope", GEO_SCOPES),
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

    __table_args__ = (UniqueConstraint("org_id", "source", "model", "text_hash"),)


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

    __table_args__ = (UniqueConstraint("org_id", "normalized_url"),)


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
    markdown: Mapped[str] = mapped_column(Text)
    char_count: Mapped[int] = mapped_column(Integer)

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

    __table_args__ = (
        UniqueConstraint("org_id", "claim_hash"),
        check_in("impl_status", IMPL_STATUSES),
        check_in("auto_status", AUTO_STATUSES),
        check_in("review_status", REVIEW_STATUSES),
        CheckConstraint("char_end IS NULL OR char_end >= char_start", name="char_range"),
        CheckConstraint("match_score BETWEEN 0 AND 1", name="match_score_range"),
        Index("ix_findings_org_category", "org_id", "category"),
        Index("ix_findings_auto_status", "auto_status"),
        Index("ix_findings_review_status", "review_status"),
    )


# --- Benchmarking & recommendations ----------------------------------------------------------


class BenchmarkScore(Base):
    __tablename__ = "benchmark_scores"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    capability_area: Mapped[str] = mapped_column(String(40))
    rubric_version: Mapped[str] = mapped_column(String(40))
    score: Mapped[int | None] = mapped_column(SmallInteger)  # NULL = unknown, never 0 by default
    coverage: Mapped[float] = mapped_column(Float, server_default="0")
    evidence_quality: Mapped[str] = mapped_column(String(10), server_default="none")
    provisional: Mapped[bool] = mapped_column(Boolean, server_default="true")
    rationale: Mapped[str | None] = mapped_column(Text)
    finding_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default="{}")
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("org_id", "capability_area", "rubric_version"),
        check_in("capability_area", CAPABILITY_AREAS),
        check_in("evidence_quality", EVIDENCE_QUALITIES),
        CheckConstraint("score BETWEEN 0 AND 3", name="score_range"),
        CheckConstraint("coverage BETWEEN 0 AND 1", name="coverage_range"),
    )


class Recommendation(Timestamps, Base):
    __tablename__ = "recommendations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    title: Mapped[str] = mapped_column(String(300))
    category: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(10))
    problem: Mapped[str] = mapped_column(Text)
    competitor_examples: Mapped[str] = mapped_column(Text)
    relevance_to_dmvma: Mapped[str] = mapped_column(Text)
    benefits_estimated: Mapped[str] = mapped_column(Text)
    effort: Mapped[str] = mapped_column(String(10))
    impact: Mapped[str] = mapped_column(String(10))
    resources: Mapped[str] = mapped_column(Text)
    steps: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    kpis: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    risks: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(10))
    evidence_strength: Mapped[str] = mapped_column(String(10))
    dmvma_overlap_note: Mapped[str | None] = mapped_column(Text)  # "already have this?" check

    review_status: Mapped[str] = mapped_column(String(20), server_default="pending", index=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(120))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)

    model: Mapped[str] = mapped_column(String(80))
    prompt_version: Mapped[str] = mapped_column(String(40))
    # Audit trail for the external-processing gate.
    used_internal_context: Mapped[bool] = mapped_column(Boolean, server_default="false")

    __table_args__ = (
        check_in("category", CAPABILITY_AREAS),
        check_in("action", ACTIONS),
        check_in("effort", LEVELS),
        check_in("impact", LEVELS),
        check_in("priority", LEVELS),
        check_in("evidence_strength", EVIDENCE_STRENGTHS),
        check_in("review_status", REVIEW_STATUSES),
    )


class RecommendationFinding(Base):
    __tablename__ = "recommendation_findings"

    recommendation_id: Mapped[int] = mapped_column(
        ForeignKey("recommendations.id", ondelete="CASCADE"), primary_key=True
    )
    finding_id: Mapped[int] = mapped_column(
        ForeignKey("findings.id", ondelete="RESTRICT"), primary_key=True
    )


# --- Cost accounting & access control ----------------------------------------------------------


class UsageRecord(Base):
    __tablename__ = "usage_records"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("research_runs.id", ondelete="SET NULL"), index=True
    )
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
