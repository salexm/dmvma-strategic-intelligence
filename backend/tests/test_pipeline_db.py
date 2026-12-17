"""Integration: ingest + rank against a real (dedicated test) Postgres database."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from dmvma_intel.db import session_scope
from dmvma_intel.ingest import (
    build_records,
    ensure_reference_org,
    read_workbook,
    upsert_organizations,
)
from dmvma_intel.models import Organization
from dmvma_intel.ranking import load_ranking_config, rank_organizations

from .synthetic import INVENTORY, make_workbook

pytestmark = pytest.mark.integration
REFERENCE_TEXT = "regional nonprofit music alliance supporting musicians careers"


@pytest.fixture
def records(tmp_path):
    cfg = load_ranking_config()
    recs, _ = build_records(read_workbook(make_workbook(tmp_path / "wb.xlsx")), cfg.gazetteer())
    return recs


def _count(session) -> int:
    return session.scalar(select(func.count()).select_from(Organization))


def test_ingest_is_idempotent(db, records) -> None:
    with session_scope(db) as s:
        first = upsert_organizations(s, records)
    with session_scope(db) as s:
        second = upsert_organizations(s, records)
        assert _count(s) == len(INVENTORY)
    assert first == {"inserted": len(INVENTORY), "updated": 0}
    assert second == {"inserted": 0, "updated": len(INVENTORY)}


def test_provenance_and_conflicts_persisted(db, records) -> None:
    with session_scope(db) as s:
        upsert_organizations(s, records)
    with session_scope(db) as s:
        rma = s.scalar(select(Organization).where(
            Organization.normalized_name == "riverbend music alliance"))
        assert len(rma.source_records) == 2
        assert rma.inventory_row["prior_category"] == "Prior category: peer"
        harmony = s.scalar(select(Organization).where(
            Organization.normalized_name == "harmony health collective"))
        assert any(c["field"] == "website_across_sources" for c in harmony.data_conflicts)


def test_reingest_preserves_ranking_and_manual_tiers(db, records) -> None:
    cfg = load_ranking_config()
    with session_scope(db) as s:
        upsert_organizations(s, records)
        rank_organizations(s, cfg, REFERENCE_TEXT)
        sym = s.scalar(select(Organization).where(
            Organization.normalized_name == "capital symphony orchestra"))
        sym.tier, sym.tier_source = "low_relevance", "manual"
    with session_scope(db) as s:
        upsert_organizations(s, records)          # re-ingest must not wipe later work
        rank_organizations(s, cfg, REFERENCE_TEXT)  # re-rank must keep manual override
    with session_scope(db) as s:
        sym = s.scalar(select(Organization).where(
            Organization.normalized_name == "capital symphony orchestra"))
        assert (sym.tier, sym.tier_source) == ("low_relevance", "manual")
        rma = s.scalar(select(Organization).where(
            Organization.normalized_name == "riverbend music alliance"))
        assert rma.relevance_score is not None and rma.tier == "core_peer"
        # No scale signal in the synthetic record → reported as unknown, not scored 0.
        assert rma.relevance_explanation["unknown_criteria"] == ["organizational_scale"]
        assert rma.criterion_scores["organizational_scale"]["score"] is None
        assert rma.relevance_explanation["keyword_baseline"] > 0


def test_reference_org_is_excluded_and_self_references_need_review(db, records) -> None:
    cfg = load_ranking_config()
    with session_scope(db) as s:
        upsert_organizations(s, records)
        ensure_reference_org(s, "Synthetic Alliance", "example.org")
        ensure_reference_org(s, "Synthetic Alliance", "example.org")  # idempotent
        results = rank_organizations(s, cfg, REFERENCE_TEXT)
    assert len(results) == len(INVENTORY)
    assert "synthetic alliance" not in {a.key for a in results}
    discount = next(a for a in results if a.key == "members discount partner")
    assert discount.tier is None and "references DMVMA" in discount.tier_reason
    # Excluded from selection, but the original record and provenance are preserved.
    with session_scope(db) as s:
        kept = s.scalar(select(Organization).where(
            Organization.normalized_name == "members discount partner"))
        assert kept is not None and kept.inventory_row["name"] == "Members Discount Partner"
    with session_scope(db) as s:
        assert _count(s) == len(INVENTORY) + 1
        ref = s.scalar(select(Organization).where(Organization.is_reference.is_(True)))
        assert ref.relevance_score is None and ref.website_url == "https://example.org"
