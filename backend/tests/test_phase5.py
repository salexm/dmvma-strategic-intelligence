"""Phase 5: evidence gate, qualitative benchmark, recommendation engine, review, report.

Fictional organizations, reserved example domains, invented text — no real data."""

from __future__ import annotations

import csv
import json
import tomllib
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from dmvma_intel import cli
from dmvma_intel.benchmark import MappingError, ProfileMapping, build_benchmark, save_benchmark
from dmvma_intel.config import load_benchmark_config
from dmvma_intel.db import session_scope
from dmvma_intel.evidence import (
    MASK,
    QualificationError,
    collect_evidence,
    mask_money,
    parse_qualifications,
    practices_for,
)
from dmvma_intel.extraction import evidence_text
from dmvma_intel.models import (
    CAPABILITY_AREAS,
    CapabilityAssessment,
    ContentSnapshot,
    Finding,
    FindingEvidence,
    FindingLink,
    FindingReview,
    Organization,
    Recommendation,
    RecommendationFinding,
    RecommendationReview,
    ResearchRun,
    SourcePage,
)
from dmvma_intel.normalize import normalize_name
from dmvma_intel.profile import DmvmaProfile
from dmvma_intel.recommendations import (
    Playbook,
    PlaybookEntry,
    PlaybookError,
    confidence_for,
    current_recommendations,
    export_recommendation_reviews,
    generate,
    import_recommendation_reviews,
    load_playbook,
    publishable_recommendations,
    refresh_staleness,
    score_entry,
    shown_reason,
    wording_problems,
)
from dmvma_intel.report import build_blocks, plan_roadmap, render_html, render_markdown
from dmvma_intel.research import content_hash as snapshot_hash
from dmvma_intel.review import content_hash

from .synthetic import PROFILE_TOML

CFG = load_benchmark_config()
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
LATER = datetime(2026, 12, 24, 12, tzinfo=UTC)
integration = pytest.mark.integration
SECRET_NEED = "Synthetic constraint: income depends on one funder"


def _profile(**kw) -> DmvmaProfile:
    raw = tomllib.loads(PROFILE_TOML) | {
        "approved": True, "constraints": [SECRET_NEED + " (§9)"],
        "strategic_implications": ["Synthetic hypothesis: finish one thing first (§9)"]}
    raw["capabilities"]["funding_resilience"]["items"] = [
        {"name": "Synthetic giving tiers", "status": "planned"},
        {"name": "Synthetic grants", "status": "implemented"}]
    return DmvmaProfile.model_validate(raw | kw)


# --- Unit: qualification tags -----------------------------------------------------------------


def test_tags_parse_with_references() -> None:
    got = parse_qualifications(
        "Approved. [Q-NO-OUTCOME] text | [Q-COUNT-ONCE #7,#9] text", CFG.tags)
    assert got.tags == ("Q-COUNT-ONCE", "Q-NO-OUTCOME") and got.refs == (7, 9)
    assert parse_qualifications(None, CFG.tags).tags == ()


@pytest.mark.parametrize("note", [
    "only valid for the 2019 pilot",          # untagged caveat: must not be ignored
    "[Q-BRAND-NEW] something",                # unknown tag
    "[Q-HIST maybe]",                         # malformed
    "[q-hist] lower case",
    "[Q-HIST #4] takes no references",
    "[Q-NO-OUTCOME] fine | Q-HIST forgot the brackets",
])
def test_notes_that_cannot_be_enforced_fail_closed(note: str) -> None:
    with pytest.raises(QualificationError):
        parse_qualifications(note, CFG.tags)


def test_every_documented_tag_has_a_rule_and_caveat() -> None:
    assert set(CFG.tags) == {
        "Q-HIST", "Q-ADVERTISED", "Q-SELF-REPORTED", "Q-CURRENCY", "Q-NO-OUTCOME",
        "Q-STATUS-UNKNOWN", "Q-COUNT-ONCE", "Q-QUALITATIVE", "Q-FUND-SPECIFIC"}
    assert all(rule.caveat for rule in CFG.tags.values())


@pytest.mark.parametrize("text", ["costs $17 monthly", "over $4,250,618 paid", "CA$ 1.5 million",
                                  "about 300 CAD", "€40", "5 million dollars"])
def test_money_is_masked(text: str) -> None:
    masked = mask_money(text)
    assert MASK in masked and not any(ch.isdigit() for ch in masked.replace(MASK, ""))


def test_masking_leaves_other_numbers_alone() -> None:
    assert mask_money("Over 640 drummers since 2019") == "Over 640 drummers since 2019"


def test_practices_come_from_the_claim_and_area() -> None:
    claim = "Subscribers pay annual dues."
    assert "paid_membership" in practices_for(claim, "funding_resilience", CFG)
    assert practices_for(claim, "partnerships", CFG) == ()


# --- Unit: wording and scoring ----------------------------------------------------------------


@pytest.mark.parametrize(("text", "problem"), [
    ("Raise $5,000", "money"), ("Grow by 20%", "percentage"), ("A proven approach", "banned"),
    ("Will increase income", "banned"), ("See [#99]", "not listed"),
    ("Copy Lakeside Music Coalition", "without citing"),
])
def test_unsafe_wording_is_rejected(text: str, problem: str) -> None:
    found = wording_problems([text], {1}, ["Lakeside Music Coalition"],
                             CFG.wording.banned_phrases)
    assert len(found) == 1 and problem in found[0]


def test_wording_check_allows_plain_text() -> None:
    assert wording_problems(["Might show an unproven idea in 90 days [#1]"], {1}, [],
                            CFG.wording.banned_phrases) == []


def _item(org: int, unit: int, practice: str = "paid_membership", *, weight: float = 1.0,
          delivery: str = "implemented", specific: bool = False) -> SimpleNamespace:
    return SimpleNamespace(org_id=org, unit=unit, practices=(practice,), weight=weight,
                           delivery=delivery, specific_scope=specific)


def _entry(**kw) -> PlaybookEntry:
    base = dict(
        key="test-membership", title="Try a small membership", area="funding_resilience",
        action="pilot", summary="Try one tier [#1].", practices=["paid_membership"],
        findings=[1], needs=[{"kind": "constraint", "match": "Synthetic constraint"}],
        relevance="Peers offer it [#1].", overlap="Planned only.",
        benefits=["Could add income."], steps=[{"phase": "30", "text": "Name an owner."}],
        timeline="90 days.", feasibility=2, feasibility_reason="Small.", effort="medium",
        resources="One owner.", risks=["Low interest."], dependencies=["An owner."],
        kpis=["Members"], limitations=["Offers only."])
    return PlaybookEntry.model_validate(base | kw)


CONSTRAINT = [{"kind": "constraint", "text": "x", "status": "documented"}]


def test_score_explains_every_criterion_and_is_deterministic() -> None:
    items = [_item(1, 1), _item(2, 2)]
    first = score_entry(_entry(), CONSTRAINT, items, CFG)
    assert first == score_entry(_entry(), CONSTRAINT, list(reversed(items)), CFG)
    assert set(first["ratings"]) == {"alignment", "evidence", "feasibility", "resources"}
    assert all(r["reason"] and 0 <= r["rating"] <= 3 for r in first["ratings"].values())
    assert first["score"] == round(sum(r["rating"] * r["weight"]
                                       for r in first["ratings"].values()), 4)
    assert "not a probability" in first["note"]


def test_two_orgs_with_different_practices_do_not_corroborate() -> None:
    entry = _entry(practices=["paid_membership", "corporate_sponsorship"])
    split = score_entry(entry, CONSTRAINT,
                        [_item(1, 1), _item(2, 2, "corporate_sponsorship")], CFG)
    shared = score_entry(entry, CONSTRAINT, [_item(1, 1), _item(2, 2)], CFG)
    assert (split["evidence_strength"], shared["evidence_strength"]) == ("limited", "moderate")


def test_duplicates_and_past_activity_do_not_create_moderate_evidence() -> None:
    duplicated = [_item(1, 1), _item(1, 1), _item(1, 1)]
    past = [_item(o, u, weight=0.5, delivery="historical") for o, u in
            ((1, 1), (2, 2), (1, 3), (2, 4))]
    for items in (duplicated, past):
        assert score_entry(_entry(), CONSTRAINT, items, CFG)["evidence_strength"] == "limited"


def test_limited_evidence_and_passive_actions_cannot_be_high_priority() -> None:
    needs = CONSTRAINT + [{"kind": "hypothesis", "text": "y", "status": "working hypothesis"}]
    easy = dict(feasibility=3, effort="low")
    strong = [_item(1, 1), _item(2, 2)]
    assert score_entry(_entry(**easy), needs, strong, CFG)["band"] == "high"
    limited = score_entry(_entry(**easy), needs, [_item(1, 1)], CFG)
    assert limited["band"] == "medium" and limited["caps"] == ["limited evidence"]
    assert score_entry(_entry(action="monitor", **easy), needs, strong, CFG)["band"] == "medium"


def test_confidence_is_never_high_and_explains_itself() -> None:
    assert confidence_for("moderate", [_item(1, 1)], CONSTRAINT)[0] == "medium"
    level, why = confidence_for("limited", [_item(1, 1, specific=True)], [])
    assert level == "low" and "limited" in why and "no general" in why


def test_playbook_schema_rejects_unknown_fields_and_duplicate_keys(tmp_path) -> None:
    with pytest.raises(ValidationError):
        _entry(expected_roi="lots")
    path = tmp_path / "playbook.toml"
    with pytest.raises(PlaybookError, match="kept out of git"):
        load_playbook(path)
    book = Playbook(version="t", key_message="m", authorship_note="a",
                    recommendations=[_entry()])
    body = 'version = "t"\nkey_message = "m"\nauthorship_note = "a"\n'
    for _ in range(2):
        body += "[[recommendations]]\n" + "\n".join(
            f"{k} = {_toml(v)}" for k, v in book.recommendations[0].model_dump().items()) + "\n"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(PlaybookError, match="duplicate"):
        load_playbook(path)


def _toml(value) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k} = {_toml(v)}" for k, v in value.items()
                               if v is not None) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml, value)) + "]"
    return str(value) if isinstance(value, int) else f'"{value}"'


# --- Integration fixtures ---------------------------------------------------------------------


class World:
    """Seeds approved findings with real evidence rows, offsets, hashes and reviews."""

    def __init__(self, db) -> None:
        self.db = db
        with session_scope(db) as s:
            self.orgs = {}
            for key, name in (("river", "Riverbend Music Alliance"),
                              ("lake", "Lakeside Music Coalition"),
                              ("hill", "Hillside Songwriters Guild")):
                org = Organization(canonical_name=name, normalized_name=normalize_name(name))
                s.add(org)
                s.flush()
                self.orgs[key] = org.id
            s.add(Organization(canonical_name="Synthetic Alliance", is_reference=True,
                               normalized_name="synthetic alliance"))
        self.n = 0

    def finding(self, org: str, area: str, claim: str, *, note: str | None = "[Q-NO-OUTCOME] d",
                status: str = "implemented", approved: bool = True, excerpt: str | None = None,
                **kw) -> int:
        self.n += 1
        excerpt = excerpt or claim
        markdown = f"Welcome to page number {self.n} of this site.\n\n{excerpt}\n\nThe end."
        with session_scope(self.db) as s:
            url = f"https://{org}.example.org/p{self.n}"
            page = SourcePage(org_id=self.orgs[org], url=url, normalized_url=url,
                              discovered_via="map", fetch_status="ok")
            s.add(page)
            s.flush()
            snap = ContentSnapshot(page_id=page.id, content_hash=snapshot_hash(markdown),
                                   markdown=markdown, char_count=len(markdown))
            s.add(snap)
            s.flush()
            text = evidence_text(markdown)
            start = text.index(excerpt)
            span = dict(char_start=start, char_end=start + len(excerpt), match_method="exact",
                        match_score=1.0, stage_a_passed=True, source_url=url)
            f = Finding(org_id=self.orgs[org], snapshot_id=snap.id, category="program",
                        claim=claim, excerpt=excerpt, impl_status=status, capability_area=area,
                        extraction_model="m", prompt_version="p", claim_hash=f"h{self.n}",
                        **({"auto_status": "supported"} | span | kw))
            s.add(f)
            s.flush()
            s.add(FindingEvidence(finding_id=f.id, snapshot_id=snap.id, excerpt=excerpt,
                                  excerpt_hash=f"e{self.n}", source_span=excerpt,
                                  text_version="t", **span))
            fid = f.id
        if approved:
            self.review(fid, "approved", note)
        return fid

    def review(self, fid: int, decision: str, note: str | None = None) -> None:
        with session_scope(self.db) as s:
            f = s.get(Finding, fid)
            s.add(FindingReview(finding_id=fid, decision=decision, note=note, reviewer="Tester",
                                previous_status=f.review_status, content_hash=content_hash(f),
                                reviewed_at=NOW))
            f.review_status, f.review_note, f.reviewed_by = decision, note, "Tester"

    def seed_focus(self) -> SimpleNamespace:
        fund = "funding_resilience"
        return SimpleNamespace(
            dues=self.finding("river", fund, "Subscribers pay annual dues."),
            tier=self.finding("river", fund, "Choir membership costs $17 every month.",
                              note="[Q-ADVERTISED] d | [Q-CURRENCY] d",
                              metrics=[{"value": "$17", "description": "price"}]),
            lake=self.finding("lake", fund, "Standard membership at $83 every year.",
                              note="[Q-ADVERTISED] d | [Q-CURRENCY] d"),
            past=self.finding("lake", fund, "A bank signed an annual sponsorship in 2019.",
                              note="[Q-HIST] d", status="implemented"))


@pytest.fixture
def world(db) -> World:
    return World(db)


def _run(db, playbook: Playbook, now=NOW, profile=None):
    with session_scope(db) as s:
        evidence = collect_evidence(s, CFG)
        prof = profile or _profile()
        bench = build_benchmark(s, evidence, prof, playbook.profile_mapping, CFG)
        return generate(s, playbook, prof, evidence, bench, CFG, now)


def _book(ids: SimpleNamespace, **kw) -> Playbook:
    entry = dict(findings=[ids.dues, ids.tier, ids.lake], summary=f"One tier [#{ids.dues}].",
                 relevance=f"Riverbend Music Alliance offers it [#{ids.tier}].")
    return Playbook(version="book-1", key_message="Finish one thing first.",
                    authorship_note="Drafted by a synthetic assistant.",
                    profile_mapping=[ProfileMapping(practice="paid_membership",
                                                    area="funding_resilience",
                                                    item="Synthetic giving tiers")],
                    recommendations=[_entry(**(entry | kw))])


def _decide(db, tmp_path, decision="approve", reviewer="Tester", edit=None):
    path = tmp_path / "rec.csv"
    with session_scope(db) as s:
        refresh_staleness(s, collect_evidence(s, CFG))
        export_recommendation_reviews(s, path)
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        row |= {"decision": decision, "reviewer": reviewer} | (edit or {})
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    with session_scope(db) as s:
        return import_recommendation_reviews(s, path, collect_evidence(s, CFG), NOW)


def _publishable(db) -> list[str]:
    with session_scope(db) as s:
        return [r.key for r in publishable_recommendations(s, collect_evidence(s, CFG))]


# --- Evidence gate ----------------------------------------------------------------------------


@integration
def test_only_approved_enforceable_undisputed_findings_are_eligible(db, world) -> None:
    area = "wellness_accessibility"
    good = world.finding("river", area, "Staff follow up with each client.")
    pending = world.finding("river", area, "An unreviewed claim.", approved=False)
    stale = world.finding("river", area, "An old claim.", evidence_state="stale")
    vague = world.finding("river", area, "A vague claim.", note="careful with this one")
    injected = world.finding("river", area, "An odd claim.",
                             flags=["excerpt_injection_suspected"])
    a = world.finding("river", area, "Served 900 people.")
    b = world.finding("river", area, "Served 700 people.", approved=False)
    with session_scope(db) as s:
        s.add(FindingLink(finding_id=a, other_id=b, kind="metric_conflict"))
    with session_scope(db) as s:
        evidence = collect_evidence(s, CFG)
        assert [i.id for i in evidence.items] == [good]
        assert pending not in evidence.excluded and stale not in evidence.excluded
        assert "cannot be enforced" in evidence.excluded[vague]
        assert evidence.excluded[injected] == "disputed evidence"
        assert evidence.excluded[a] == "unresolved conflicting figures"


@integration
@pytest.mark.parametrize(("change", "reason"), [
    (lambda s, f: setattr(f, "claim", "Edited after approval."), "changed since approval"),
    (lambda s, f: setattr(s.get(ContentSnapshot, f.snapshot_id), "markdown", "Other text"),
     "does not match its hash"),
    (lambda s, f: setattr(s.scalars(select(FindingEvidence)).one(), "char_start", 3),
     "stored position"),
    (lambda s, f: setattr(s.get(Organization, f.org_id), "operating_status", "historical"),
     "not an active peer"),
])
def test_integrity_is_rechecked_on_every_run(db, world, change, reason: str) -> None:
    fid = world.finding("river", "partnerships", "Lists three partners.")
    with session_scope(db) as s:
        change(s, s.get(Finding, fid))
    with session_scope(db) as s:
        evidence = collect_evidence(s, CFG)
        assert evidence.items == [] and reason in evidence.excluded[fid]


@integration
def test_tags_change_weight_delivery_text_and_metrics(db, world) -> None:
    ids = world.seed_focus()
    unknown = world.finding("hill", "artist_access_development", "Offers coaching.",
                            note="[Q-STATUS-UNKNOWN] d")
    unrelated = world.finding("hill", "partnerships", "Meets with partners on zoning.",
                              metrics=[{"value": "318 members", "description": "size"}])
    reported = world.finding("hill", "local_promotion_events", "Hosts 40 shows.",
                             note="[Q-SELF-REPORTED] d",
                             metrics=[{"value": "40", "description": "shows"}])
    qualitative = world.finding("hill", "local_promotion_events", "Runs 12 camps.",
                                note="[Q-QUALITATIVE] d",
                                metrics=[{"value": "12", "description": "camps"}])
    with session_scope(db) as s:
        items = collect_evidence(s, CFG).by_id()
        original = s.get(Finding, ids.tier)
        assert "$17" in original.claim and original.metrics[0]["value"] == "$17"  # untouched
    assert "$" not in items[ids.tier].statement and MASK in items[ids.tier].statement
    assert items[ids.tier].metrics == ()
    assert (items[ids.past].delivery, items[ids.past].weight) == ("historical", 0.5)
    assert items[unknown].delivery == "unknown"
    assert items[unrelated].metrics == () and items[unrelated].dropped_metrics == ("318 members",)
    assert items[reported].metrics[0]["self_reported"] is True
    assert items[qualitative].metrics == ()


@integration
def test_duplicates_count_once(db, world) -> None:
    area = "funding_resilience"
    a = world.finding("river", area, "Subscribers pay annual dues.")
    b = world.finding("river", area, "Annual dues are paid by subscribers.",
                      note=f"[Q-COUNT-ONCE #{a}] d")
    same = "Yearly passes pay for rehearsal rooms and a summer open mic."
    c = world.finding("river", area, "Yearly passes pay for rehearsal rooms.", excerpt=same)
    d = world.finding("river", "local_promotion_events", "Runs a summer open mic.",
                      excerpt=same)
    bridge = world.finding("river", area, "Unreviewed twin.", approved=False)
    e = world.finding("river", area, "Friends give monthly.", note=f"[Q-COUNT-ONCE #{bridge}] d")
    f = world.finding("river", area, "Monthly giving by friends.",
                      note=f"[Q-COUNT-ONCE #{bridge}] d")
    with session_scope(db) as s:
        unit = {i.id: i.unit for i in collect_evidence(s, CFG).items}
    assert unit[a] == unit[b] and unit[c] == unit[d] and unit[e] == unit[f]
    assert len(set(unit.values())) == 3


# --- Benchmark --------------------------------------------------------------------------------


@integration
def test_benchmark_keeps_unknown_separate_from_zero(db, world) -> None:
    ids = world.seed_focus()
    world.finding("hill", "partnerships", "Unreviewed partner list.", approved=False)
    with session_scope(db) as s:
        evidence = collect_evidence(s, CFG)
        bench = build_benchmark(s, evidence, _profile(), _book(ids).profile_mapping, CFG)
        assert save_benchmark(s, bench, NOW)["created"] == 3 * len(CAPABILITY_AREAS)
    with session_scope(db) as s:
        rows = {(r.org_id, r.capability_area): r for r in s.scalars(select(CapabilityAssessment))}
    river = rows[world.orgs["river"], "funding_resilience"]
    assert (river.state, river.maturity) == ("observed", "multiple_practices")
    assert (river.coverage, river.confidence) == ("moderate", "medium")
    unknown = rows[world.orgs["hill"], "partnerships"]
    assert unknown.state == "unknown" and unknown.maturity is None and unknown.confidence is None
    assert unknown.unreviewed_findings == 1 and "not proof of absence" in unknown.rationale
    funding = bench.area("funding_resilience")
    assert funding.sufficient and not bench.area("partnerships").sufficient
    paid = next(p for p in bench.practices if p.practice == "paid_membership")
    assert paid.reading == "started_or_unproven" and len(paid.current_peers) == 2
    sponsor = next(p for p in bench.practices if p.practice == "corporate_sponsorship")
    assert sponsor.reading == "no_current_example" and sponsor.dmvma_status == "not_documented"
    with session_scope(db) as s:  # idempotent: timestamps move only when content does
        again = save_benchmark(s, bench, LATER)
        assert again["unchanged"] == 24 and again["updated"] == again["created"] == 0
        assert s.scalar(select(func.max(CapabilityAssessment.computed_at))) == NOW


@integration
def test_benchmark_never_stores_profile_text_and_needs_approval(db, world) -> None:
    ids = world.seed_focus()
    with session_scope(db) as s:
        evidence = collect_evidence(s, CFG)
        save_benchmark(s, build_benchmark(s, evidence, _profile(), [], CFG), NOW)
        stored = " ".join(str(r.__dict__) for r in s.scalars(select(CapabilityAssessment)))
        assert "Synthetic" not in stored
        with pytest.raises(MappingError, match="not approved"):
            build_benchmark(s, evidence, _profile(approved=False), [], CFG)
        bad = ProfileMapping(practice="paid_membership", area="partnerships", item="Nope")
        with pytest.raises(MappingError, match="no item"):
            build_benchmark(s, evidence, _profile(), [bad], CFG)
    assert ids


# --- Generation -------------------------------------------------------------------------------


@integration
def test_generation_is_grounded_and_idempotent(db, world) -> None:
    ids = world.seed_focus()
    assert _run(db, _book(ids)).created == ["test-membership"]
    with session_scope(db) as s:
        rec = current_recommendations(s)[0]
        assert (rec.review_status, rec.evidence_strength, rec.version) == ("pending", "moderate",
                                                                           1)
        assert rec.generated_at == NOW and rec.method_version == CFG.version
        assert any("Currency" in x for x in rec.evidence_limitations)
        links = list(s.scalars(select(RecommendationFinding)))
        assert {link.finding_id for link in links} == {ids.dues, ids.tier, ids.lake}
        assert all(link.finding_hash and link.review_id for link in links)
    # Same inputs later, or a new playbook version with the same wording: nothing changes.
    renamed = _book(ids).model_copy(update={"version": "book-2"})
    assert _run(db, renamed, LATER).unchanged == ["test-membership"]
    with session_scope(db) as s:
        assert current_recommendations(s)[0].generated_at == NOW


@integration
def test_new_wording_keeps_rows_and_approvals_from_before(db, world, tmp_path) -> None:
    ids = world.seed_focus()
    _run(db, _book(ids))
    with session_scope(db) as s:  # as stored until 2026-12-23
        rec = current_recommendations(s)[0]
        detail = json.loads(json.dumps(rec.priority_detail))
        reason = detail["ratings"]["evidence"]["reason"]
        assert "distinct finding" in reason
        old = reason.replace("distinct finding", "independent fact")
        detail["ratings"]["evidence"]["reason"] = old
        rec.priority_detail = detail
    assert _decide(db, tmp_path).applied == 1
    assert _run(db, _book(ids), LATER).unchanged == ["test-membership"]
    assert _publishable(db) == ["test-membership"]
    with session_scope(db) as s:
        stored = current_recommendations(s)[0].priority_detail["ratings"]["evidence"]["reason"]
        assert stored == old and shown_reason(stored) == reason


@integration
def test_changed_input_creates_new_pending_version(db, world, tmp_path) -> None:
    ids = world.seed_focus()
    _run(db, _book(ids))
    assert _decide(db, tmp_path).applied == 1 and _publishable(db) == ["test-membership"]
    assert _run(db, _book(ids, timeline="120 days.")).new_versions == ["test-membership"]
    assert _publishable(db) == []  # approval never carries over to different content
    with session_scope(db) as s:
        old, new = s.scalars(select(Recommendation).order_by(Recommendation.version))
        assert (old.is_current, old.inactive_reason, old.review_status) == (
            False, "superseded", "approved")
        assert (new.version, new.review_status) == (2, "pending")
        assert s.scalar(select(func.count()).select_from(RecommendationReview)) == 1
    empty = _book(ids).model_copy(update={"recommendations": []})
    assert _run(db, empty).retired == ["test-membership"]


@integration
@pytest.mark.parametrize(("kw", "message"), [
    ({"benefits": ["Adds income."]}, "possibility"),
    ({"summary": "Copy Hillside Songwriters Guild."}, "without citing"),
    ({"practices": ["teleportation"]}, "unknown practice"),
    ({"needs": [{"kind": "constraint", "match": "Not in the profile"}]}, "matches 0"),
    ({"kpis": ["Grow 20%"]}, "percentage"),
])
def test_ungrounded_playbook_generates_nothing(db, world, kw, message: str) -> None:
    ids = world.seed_focus()
    with pytest.raises(PlaybookError, match=message):
        _run(db, _book(ids, **kw))
    with session_scope(db) as s:
        assert current_recommendations(s) == []


@integration
def test_insufficient_areas_and_weak_adopt_are_blocked(db, world) -> None:
    ids = world.seed_focus()
    lone = world.finding("river", "partnerships", "Lists three partners.")
    book = _book(ids)
    weak = _entry(key="weak-adopt", action="adopt", findings=[ids.dues], summary="s",
                  relevance="r")
    gap = _entry(key="gap-area", area="partnerships", findings=[lone], summary="s",
                 relevance="r", practices=["named_partner_network"])
    wrong = _entry(key="wrong-practice", findings=[ids.past], summary="s", relevance="r")
    report = _run(db, book.model_copy(update={
        "recommendations": [*book.recommendations, weak, gap, wrong]}))
    assert report.created == ["test-membership"]
    assert "'adopt' needs moderate" in report.blocked["weak-adopt"][0]
    assert "insufficiently researched" in report.blocked["gap-area"][0]
    assert "declared practice" in report.blocked["wrong-practice"][0]


@integration
@pytest.mark.parametrize("cause", ["rejected", "retagged", "stale", "edited"])
def test_lost_or_changed_evidence_makes_an_approved_recommendation_unpublishable(
        db, world, tmp_path, cause: str) -> None:
    ids = world.seed_focus()
    _run(db, _book(ids))
    _decide(db, tmp_path)
    assert _publishable(db) == ["test-membership"]
    if cause == "rejected":
        world.review(ids.dues, "rejected")
    elif cause == "retagged":
        world.review(ids.dues, "approved", "[Q-HIST] d")
    else:
        with session_scope(db) as s:
            f = s.get(Finding, ids.dues)
            if cause == "stale":
                f.evidence_state = "stale"
            else:
                f.claim = "Subscribers pay annual dues of any size."
    assert _publishable(db) == []  # even before anything refreshes the stored flag
    with session_scope(db) as s:
        reasons = refresh_staleness(s, collect_evidence(s, CFG))
        assert f"#{ids.dues}" in reasons["test-membership"][0]
        assert current_recommendations(s)[0].evidence_state == "stale"
    if cause == "rejected":  # cannot be regenerated or approved, but recovers with the evidence
        assert "test-membership" in _run(db, _book(ids)).blocked
        assert "stale evidence" in _decide(db, tmp_path).errors[0]
        world.review(ids.dues, "approved", "[Q-NO-OUTCOME] d")
        assert _publishable(db) == ["test-membership"]


# --- Review -----------------------------------------------------------------------------------


@integration
def test_review_is_all_or_nothing_and_append_only(db, world, tmp_path) -> None:
    ids = world.seed_focus()
    _run(db, _book(ids))
    assert "changed since export" in _decide(db, tmp_path, edit={"title": "Mine now"}).errors[0]
    assert "reviewer" in _decide(db, tmp_path, reviewer="").errors[0]
    assert _decide(db, tmp_path, decision="").blank == 1
    assert _publishable(db) == []
    assert _decide(db, tmp_path).applied == 1
    assert _decide(db, tmp_path).unchanged == 1
    assert _decide(db, tmp_path, decision="reject").applied == 1
    with session_scope(db) as s:
        history = list(s.scalars(select(RecommendationReview).order_by(RecommendationReview.id)))
        assert [(h.previous_status, h.decision) for h in history] == [
            ("pending", "approved"), ("approved", "rejected")]
        assert all(h.reviewer == "Tester" and h.reviewed_at == NOW for h in history)
    assert _publishable(db) == []


@integration
def test_direct_database_approval_or_edit_is_not_publishable(db, world, tmp_path) -> None:
    ids = world.seed_focus()
    _run(db, _book(ids))
    with session_scope(db) as s:
        rec = current_recommendations(s)[0]
        rec.review_status, rec.reviewed_by, rec.reviewed_at = "approved", "Nobody", NOW
    assert _publishable(db) == []  # no review on record
    _decide(db, tmp_path)
    assert _publishable(db) == ["test-membership"]
    with session_scope(db) as s:
        current_recommendations(s)[0].summary = "Quietly changed after approval."
    assert _publishable(db) == []


# --- Report -----------------------------------------------------------------------------------


def _blocks(db, playbook, **kw):
    with session_scope(db) as s:
        evidence = collect_evidence(s, CFG)
        bench = build_benchmark(s, evidence, _profile(), playbook.profile_mapping, CFG)
        return build_blocks(s, bench, evidence, playbook, CFG, NOW, **kw)


@integration
def test_report_has_every_section_and_only_safe_content(db, world, tmp_path) -> None:
    ids = world.seed_focus()
    evil = world.finding("hill", "funding_resilience",
                         "Friends pay annual dues <script>alert(1)</script> | [x](javascript:1).",
                         excerpt="Subscribers pay annual dues at the guild.")
    book = _book(ids, findings=[ids.dues, ids.tier, ids.lake, evil])
    _run(db, book)
    blocks = _blocks(db, book)
    md, page = render_markdown(blocks), render_html(blocks)
    assert (md, page) == (render_markdown(_blocks(db, book)), render_html(_blocks(db, book)))
    for text in ("Executive summary", "How the organizations compare", "priority order",
                 "Recommendation cards", "30/60/90-day plan", "Research gaps", "Sources",
                 "DRAFT FOR REVIEW", "Not known", "hypotheses to test, not promises",
                 "Drafted by a synthetic assistant"):
        assert text in md and text in page
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "\\[x\\](javascript" in md  # escaped brackets: plain text, not a link
    assert "$17" not in md and "$83" not in page and "§" not in md
    for fid in (ids.dues, ids.tier, ids.lake, evil):  # every citation resolves to a source row
        assert f'id="s{fid}"' in page
    with pytest.raises(ValueError, match="nothing to publish"):
        _blocks(db, book, final=True)
    _decide(db, tmp_path)
    final = render_markdown(_blocks(db, book, final=True))
    assert "DRAFT" not in final
    # Approving the advice never reads as a leadership decision to implement it.
    for text in (md, final):
        assert "Advice, not decisions" in text and "This report records no such decision" in text
        assert "**Leadership decision to go ahead:** Not recorded in this report" in text
    assert "Approved as advice" in final and "Approved as advice" not in md
    assert "not a decision to carry it out" in final


def test_roadmap_limits_starts_and_skips_rejected_and_stale() -> None:
    def rec(area, action="pilot", status="pending", state="current"):
        return SimpleNamespace(category=area, action=action, review_status=status,
                               evidence_state=state)
    recs = [rec("a"), rec("a"), rec("a"), rec("b", status="rejected"), rec("b", state="stale"),
            rec("c", "monitor"), rec("b"), rec("c"), rec("d")]
    road = plan_roadmap(recs, CFG)
    assert [r.category for r in road.active] == ["a", "a", "b", "c"]
    assert [r.category for r in road.next_up] == ["a", "d"]
    assert [r.action for r in road.waiting] == ["monitor"]


# --- CLI + confidentiality --------------------------------------------------------------------


@integration
def test_cli_flow_is_offline_and_writes_only_to_private_paths(db, world, tmp_path, monkeypatch,
                                                              capsys) -> None:
    import httpx

    def no_network(*args, **kwargs):
        raise AssertionError("Phase 5 must not make external requests")

    ids = world.seed_focus()
    book = _book(ids)
    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(cli, "make_engine", lambda: db)
    monkeypatch.setattr(cli, "load_profile", _profile)
    monkeypatch.setattr(cli, "load_playbook", lambda: book)
    monkeypatch.setattr(cli, "REPORTS", tmp_path / "reports")
    monkeypatch.setattr(cli, "REVIEW_DIR", tmp_path / "review")
    cli.main(["benchmark"])
    cli.main(["recommend"])
    cli.main(["recommend-review-export"])
    cli.main(["strategy-report"])
    with pytest.raises(SystemExit, match="nothing to publish"):
        cli.main(["strategy-report", "--final"])
    out = capsys.readouterr()
    assert SECRET_NEED not in out.out + out.err  # internal needs never reach the console
    written = sorted(p.name for p in tmp_path.rglob("*") if p.is_file())
    assert written[-2:] == ["strategy_preview.html", "strategy_preview.md"] and len(written) == 3
    with session_scope(db) as s:
        run = s.scalars(select(ResearchRun)).one()
        assert (run.kind, run.status) == ("recommendation", "succeeded")
        assert run.config["external_calls"] == 0 and SECRET_NEED not in str(run.counts)
    book.recommendations[0].benefits = ["Adds income."]
    with pytest.raises(SystemExit, match="Nothing generated"):
        cli.main(["recommend"])


def test_public_methodology_config_is_generic() -> None:
    """The committed config must not name organizations or carry DMVMA's internal mapping."""
    text = (cli.REPO_ROOT / "config" / "benchmark.toml").read_text(encoding="utf-8")
    assert "http" not in text and "[#" not in text and "profile_mapping" not in text
    assert set(CFG.focus_areas) <= set(CAPABILITY_AREAS)
    assert {p.area for p in CFG.practices} == set(CAPABILITY_AREAS)
