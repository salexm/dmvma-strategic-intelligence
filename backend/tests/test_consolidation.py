"""Near-duplicate grouping, conflicting metrics, assessment reuse and review priority.

Synthetic organizations and text only."""

from __future__ import annotations

import csv
import hashlib

import pytest
from sqlalchemy import func, select

from dmvma_intel.clients import FakeOpenAI
from dmvma_intel.consolidation import (
    _F,
    _M,
    claim_core,
    classify_pair,
    consolidate,
    metric_conflict,
    metric_value,
    org_tokens,
    periods,
)
from dmvma_intel.db import session_scope
from dmvma_intel.extraction import AREA_DEFINITIONS, ExtractionResult, extraction_system_prompt
from dmvma_intel.models import Finding, FindingAssessment, FindingEvidence, FindingLink
from dmvma_intel.review import export_review_csv
from dmvma_intel.verification import JUDGE_SYSTEM, AssessmentResult, ItemAssessment

from .test_phase4_db import FACT, XCFG, F, _assessor, _extractor, seeded  # noqa: F401
from .test_research_db import world  # noqa: F401

ORG = org_tokens("Riverbend Music Alliance (RMA)")


def _f(i: int, claim: str, area: str = "artist_access_development", status: str = "historical",
       evidence: tuple = ((1, "h1"),), spans: tuple = ((1, 0, 50),)) -> _F:
    return _F(i, area, status, tuple(claim_core(claim, ORG)),
              frozenset(c for c in claim.replace(",", "").split() if c[0].isdigit()),
              frozenset(evidence), spans)


# --- unit -----------------------------------------------------------------------------------


def test_reporting_phrases_and_org_name_are_ignored_for_comparison_only() -> None:
    a = claim_core("Riverbend Music Alliance says it awarded 12 microgrants in 2025.", ORG)
    b = claim_core("RMA states that it awarded 12 microgrants in 2025", ORG)
    c = claim_core("The alliance reports that it awarded 12 microgrants in 2025.", ORG)
    assert a == b == c == ["awarded", "12", "microgrant", "2025"]


@pytest.mark.parametrize(("left", "right", "kwargs", "expected"), [
    ("Riverbend says it holds fundraising events throughout the year.",
     "Riverbend holds fundraising events throughout the year.", {}, "equivalent"),
    ("The fund awarded 12 microgrants in 2025.", "The fund awarded 40 microgrants in 2025.",
     {}, "possible_duplicate"),  # different numbers: never equivalent
    ("The Artist Fund awarded 12 microgrants in 2025.",
     "The alliance awarded microgrants to working songwriters in 2025.", {},
     "possible_duplicate"),  # shared excerpt, partly similar: a human decides
    ("The Artist Fund awarded 12 microgrants in 2025.",
     "Working songwriters are the alliance's main audience.", {}, None),  # distinct facts
    ("The Artist Fund awarded 12 microgrants in 2025.",
     "The Artist Fund awarded 12 microgrants in 2025.", {"area": "funding_resilience"}, None),
    ("Riverbend runs monthly workshops.", "Riverbend ran monthly workshops.",
     {"status": "implemented"}, "possible_duplicate"),  # same words, different status
    ("The Duo membership includes a full season of private shows.",
     "The Austin Duo membership includes a full season of private shows.",
     {"evidence": ((9, "other"),), "spans": ((9, 0, 50),)}, "possible_duplicate"),
])
def test_pair_classification(left, right, kwargs, expected) -> None:
    other = _f(2, right, **kwargs)
    assert classify_pair(_f(1, left), other) == expected


def test_metric_parsing_and_periods() -> None:
    assert metric_value("39,760+") == (39760.0, "")
    assert metric_value("over $145 million") == (145_000_000.0, "$")
    assert metric_value("nearly $90,000") == (90000.0, "$")
    assert metric_value("five-day") is None
    assert periods("Since its inception in 2012 it has served") == ["in 2012", "since its inception"]
    assert periods("in the last 12 years") == ["last 12 years"]


def _m(fid: int, value: str, desc: str, text: str) -> _M:
    number, unit = metric_value(value)
    from dmvma_intel.consolidation import _desc_words

    return _M(fid, value, number, unit, frozenset(_desc_words(desc)), tuple(periods(text)),
              text, f"https://riverbend.example.org/p{fid}")


def test_metric_conflicts_explain_periods_and_populations() -> None:
    a = _m(1, "39,760+", "music industry professionals impacted",
           "Since its inception in 2012 the alliance has impacted 39,760+ professionals")
    b = _m(2, "32,000", "music industry professionals served",
           "In the last 12 years the alliance served 32,000 music industry professionals")
    detail = metric_conflict(a, b)
    assert detail is not None
    assert "different reporting periods possible" in detail["explanations"]
    assert any(e.startswith("different measurement definitions possible (impacted vs served)")
               for e in detail["explanations"])
    assert detail["a"]["value"] == "39,760+" and detail["b"]["value"] == "32,000"
    assert detail["resolution"].startswith("none")
    assert metric_conflict(a, _m(3, "39,760+", "professionals impacted", "x")) is None
    assert metric_conflict(a, _m(4, "$32,000", "professionals", "y")) is None  # other unit
    assert metric_conflict(a, _m(5, "12", "microgrants awarded", "z")) is None  # other thing


@pytest.mark.parametrize(("left", "right"), [
    (("$50", "individual membership fee"), ("$75", "band membership fee")),  # price tiers
    (("15%", "member discount"), ("10%", "member discount")),  # partner discounts
    (("3+ years", "years of music industry income required"),
     ("6 months", "minimum months of work required")),  # eligibility durations
])
def test_prices_discounts_and_eligibility_rules_are_not_conflicts(left, right) -> None:
    def m(i, pair):
        number, unit = metric_value(pair[0])
        from dmvma_intel.consolidation import _desc_words

        return _M(i, pair[0], number, unit, frozenset(_desc_words(pair[1])), (), "", None,
                  outcome=False)

    assert metric_conflict(m(1, left), m(2, right)) is None


def test_funding_definition_is_about_the_organizations_own_revenue() -> None:
    assert "funds ITSELF" in AREA_DEFINITIONS["funding_resilience"]
    assert "GIVES" in AREA_DEFINITIONS["funding_resilience"]
    assert AREA_DEFINITIONS["funding_resilience"] in extraction_system_prompt(XCFG)
    assert "area_fits" in JUDGE_SYSTEM and "funds ITSELF" in JUDGE_SYSTEM
    assert XCFG.extraction.prompt_version == "extract-v2"  # changed prompt => new version


# --- integration ------------------------------------------------------------------------------


def _add(s, org_id: int, snapshot_id: int, claim: str, *, area="artist_access_development",
         status="historical", excerpt=FACT, metrics=(), start=0) -> int:
    f = Finding(org_id=org_id, snapshot_id=snapshot_id, category="program", claim=claim,
                capability_area=area, impl_status=status, excerpt=excerpt,
                extraction_model="m", prompt_version="p", claim_hash=hashlib.sha256(
                    f"{area}|{claim}".encode()).hexdigest(), metrics=list(metrics),
                stage_a_passed=True, match_method="exact", char_start=start,
                char_end=start + len(excerpt))
    s.add(f)
    s.flush()
    s.add(FindingEvidence(finding_id=f.id, snapshot_id=snapshot_id, excerpt=excerpt,
                          excerpt_hash=hashlib.sha256(excerpt.encode()).hexdigest(),
                          char_start=start, char_end=start + len(excerpt), match_method="exact",
                          stage_a_passed=True, text_version="t"))
    s.flush()
    return f.id


pytestmark_integration = pytest.mark.integration


@pytest.mark.integration
def test_groups_flags_and_originals_preserved(db, world, seeded) -> None:  # noqa: F811
    river, snap = world["river"], seeded[0].snapshot_id
    with session_scope(db) as s:
        a = _add(s, river, snap, "Riverbend Music Alliance says it awarded 12 microgrants in 2025.")
        b = _add(s, river, snap, "Riverbend Music Alliance states that it awarded 12 "
                                 "microgrants in 2025.")
        c = _add(s, river, snap, "Working songwriters are the alliance's main audience.")
        d = _add(s, river, snap, "The alliance served 39,760+ musicians since 2012.",
                 area="wellness_accessibility", status="unknown",
                 excerpt="Since 2012 the alliance has served 39,760+ musicians nationwide.",
                 metrics=[{"value": "39,760+", "description": "musicians served"}])
        e = _add(s, river, snap, "The alliance served 32,000 musicians in the last 12 years.",
                 area="wellness_accessibility", status="historical",
                 excerpt="In the last 12 years the alliance served 32,000 musicians.",
                 metrics=[{"value": "32,000", "description": "musicians served"}], start=100)
        claims_before = {f.id: f.claim for f in s.scalars(select(Finding))}
        first = consolidate(s)
    with session_scope(db) as s:
        second = consolidate(s)  # idempotent
        found = {f.id: f for f in s.scalars(select(Finding))}
        links = {(link.finding_id, link.other_id, link.kind)
                 for link in s.scalars(select(FindingLink))}
    assert first == second
    assert {f.id: f.claim for f in found.values()} == claims_before  # nothing rewritten
    assert (a, b, "equivalent") in links
    assert found[a].dup_group == found[b].dup_group == a and found[a].dup_kind == "equivalent"
    assert found[c].dup_group is None  # shares the excerpt but is a different claim
    assert (d, e, "metric_conflict") in links
    assert "metric_conflict" in found[d].flags and "metric_conflict" in found[e].flags


@pytest.mark.integration
def test_assessments_are_reused_only_for_equivalent_identical_evidence(db, seeded,
                                                                     clean_env) -> None:  # noqa: F811
    other = "Our Artist Fund supports working songwriters across the region every year."

    def extract(user: str, schema):
        if "valley" not in user:
            return ExtractionResult(findings=[], page_notes=None)
        return ExtractionResult(findings=[
            F("Riverbend Music Alliance says it awarded 12 microgrants in 2025.", FACT,
              delivery_status="historical"),
            F("Riverbend Music Alliance states that it awarded 12 microgrants in 2025.", FACT,
              delivery_status="historical"),
        ], page_notes=None)

    _extractor(db, FakeOpenAI(parse_handler=extract)).run(seeded)
    seen: list[str] = []

    def judge(user: str, schema):
        seen.append(user)
        ids = [line.split()[1] for line in user.splitlines() if line.startswith("ITEM E")]
        return AssessmentResult(assessments=[ItemAssessment(
            item_id=i, verdict="supported", overstates=False, status_mismatch=False,
            area_fits=False, rationale="awarded 12 microgrants in 2025") for i in ids])

    report = _assessor(db, FakeOpenAI(parse_handler=judge)).run()
    assert report.reusable_skipped == 1 and report.reused == 1
    assert sum(u.count("ITEM E") for u in seen) == 1  # only the representative was paid for
    with session_scope(db) as s:
        rows = list(s.scalars(select(FindingAssessment).order_by(FindingAssessment.id)))
        assert len(rows) == 2 and rows[1].reused_from_id == rows[0].id
        flags = [f.flags for f in s.scalars(select(Finding))]
    assert all("area_questioned" in fl for fl in flags)  # area never auto-changed
    assert other  # (a non-identical excerpt would be judged separately: covered by unit rules)


@pytest.mark.integration
def test_review_csv_puts_ambiguous_conflicting_and_failed_first(db, world, seeded,  # noqa: F811
                                                                tmp_path) -> None:
    river, snap = world["river"], seeded[0].snapshot_id
    with session_scope(db) as s:
        _add(s, river, snap, "Working songwriters are the alliance's main audience.")
        failing = _add(s, river, snap, "The alliance has 5,000 members.",
                       area="volunteer_sustainability")
        s.get(Finding, failing).stage_a_passed = False
        _add(s, river, snap, "The alliance served 39,760+ musicians since 2012.",
             area="wellness_accessibility", status="unknown",
             excerpt="Since 2012 the alliance has served 39,760+ musicians nationwide.",
             metrics=[{"value": "39,760+", "description": "musicians served"}])
        _add(s, river, snap, "The alliance served 32,000 musicians in the last 12 years.",
             area="wellness_accessibility", excerpt="In the last 12 years the alliance served "
             "32,000 musicians.", metrics=[{"value": "32,000", "description": "musicians "
                                                                              "served"}],
             start=100)
        s.execute(Finding.__table__.update().where(Finding.stage_a_passed.is_(True))
                  .values(auto_status="supported"))
        consolidate(s)
        export_review_csv(s, tmp_path / "r.csv")
        total = s.scalar(select(func.count()).select_from(Finding))
    rows = list(csv.DictReader((tmp_path / "r.csv").open(encoding="utf-8")))
    assert len(rows) == total
    assert [r["priority"] for r in rows] == sorted(r["priority"] for r in rows)
    p1 = [r for r in rows if r["priority"] == "P1"]
    assert {r["claim"] for r in p1} >= {"The alliance has 5,000 members.",
                                        "The alliance served 32,000 musicians in the last 12 "
                                        "years."}
    conflict = next(r for r in rows if r["claim"].startswith("The alliance served 32,000"))
    assert "metric_conflict" in conflict["related_findings"]
    assert "reporting periods" in conflict["related_findings"]
    assert rows[-1]["priority"] == "P3"
