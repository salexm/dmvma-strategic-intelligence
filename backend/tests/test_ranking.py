from __future__ import annotations

import dataclasses

import pytest

from dmvma_intel.ingest import build_records, read_workbook
from dmvma_intel.ranking import (
    EXCLUDED_FROM_SCORING,
    CriterionResult,
    OrgFeatures,
    RankingConfig,
    RuleScorer,
    aggregate,
    build_shortlist,
    cosine,
    keyword_scores,
    load_ranking_config,
    select_pilot,
    semantic_score,
)

from .synthetic import INVENTORY, make_workbook


@pytest.fixture(scope="module")
def cfg() -> RankingConfig:
    return load_ranking_config()


@pytest.fixture(scope="module")
def assessed(cfg, tmp_path_factory):
    path = make_workbook(tmp_path_factory.mktemp("wb") / "synthetic.xlsx")
    records, _ = build_records(read_workbook(path), cfg.gazetteer())
    scorer = RuleScorer(cfg)
    return {r.normalized_name: scorer.assess(OrgFeatures.from_org(r)) for r in records}


@pytest.mark.parametrize(
    ("key", "tier"),
    [
        ("riverbend music alliance", "core_peer"),
        ("lakeside music coalition", "strategic_benchmark"),
        ("harmony health collective", "capability_analog"),
        ("gigstream app", "commercial_platform"),
        ("crisis line example", "potential_partner"),
        ("capital symphony orchestra", "potential_partner"),
        ("unknown lead", None),
    ],
)
def test_tiers_keep_peers_benchmarks_analogs_partners_and_platforms_separate(
        assessed, key, tier) -> None:
    assert assessed[key].tier == tier, assessed[key].tier_reason


def test_unknown_criteria_are_none_never_zero(assessed, cfg) -> None:
    lead = assessed["unknown lead"]
    active = [c for c, r in lead.criteria.items() if r.weight > 0]
    assert all(lead.criteria[c].score is None for c in active)
    assert lead.raw_score is None
    assert lead.coverage == 0.0
    assert lead.ranking_score == cfg.scoring.prior
    assert set(lead.unknown_criteria()) == set(active)


def test_aggregate_renormalises_over_known_weights() -> None:
    criteria = {
        "a": CriterionResult(3, 0.5),
        "b": CriterionResult(None, 0.25),   # unknown: excluded, not counted as 0
        "c": CriterionResult(1, 0.25),
        "d": CriterionResult(None, 0.0),    # zero-weight criteria never affect coverage
    }
    raw, coverage = aggregate(criteria)
    assert raw == pytest.approx((0.5 * 3 + 0.25 * 1) / 0.75)
    assert coverage == pytest.approx(0.75)


def test_shrinkage_stops_sparse_records_from_outranking_well_evidenced_ones(cfg) -> None:
    scorer = RuleScorer(cfg)
    sparse = OrgFeatures("sparse", "Sparse Org", None, "dmv")  # geography only: 3/3
    rich = scorer.assess(OrgFeatures(
        "rich", "Rich Music Alliance", "https://rich.example.org", "dmv",
        mission="Nonprofit alliance supporting the regional music community and artist careers",
        audience="musicians and music industry professionals",
        org_type="nonprofit music association",
        programs="showcases; workshops; mentorship; wellness referrals"))
    thin = scorer.assess(sparse)
    assert thin.raw_score == 3.0 and thin.coverage < 0.2
    assert rich.ranking_score > thin.ranking_score


def test_prior_labels_and_notes_cannot_influence_scores(cfg, tmp_path) -> None:
    """Label-leakage guard: changing every excluded column leaves assessments identical."""
    assert not {f.name for f in dataclasses.fields(OrgFeatures)} & set(EXCLUDED_FROM_SCORING)
    altered = [dict(row) | {k: "Direct competitor — very relevant to DMVMA, pursue partnership"
                            for k in EXCLUDED_FROM_SCORING} for row in INVENTORY]
    scorer = RuleScorer(cfg)

    def run(rows, name):
        records, _ = build_records(read_workbook(make_workbook(tmp_path / name, rows, [])),
                                   cfg.gazetteer())
        out = {}
        for r in records:
            a = scorer.assess(OrgFeatures.from_org(r))
            out[r.normalized_name] = (a.ranking_score, a.tier, a.criterion_json())
        return out

    assert run(INVENTORY, "a.xlsx") == run(altered, "b.xlsx")


def test_explanation_is_complete_and_consistent(assessed, cfg) -> None:
    a = assessed["riverbend music alliance"]
    exp = a.explanation(cfg.version)
    assert sum(c["contribution"] for c in exp["contributions"]) == pytest.approx(a.raw_score)
    assert "semantic_similarity" not in exp["unknown_criteria"]  # weight 0 in Stage A
    assert exp["tier_reason"] and exp["summary"].startswith("Ranking score")
    assert "wellness_accessibility" in exp["capability_areas"]


def test_keyword_baseline_prefers_lexically_similar_orgs(assessed) -> None:
    feats = [OrgFeatures("a", "Music Alliance", None, "dmv",
                         mission="regional music alliance supporting musicians careers"),
             OrgFeatures("b", "Tax Firm", None, "dmv", mission="corporate tax accounting")]
    scores = keyword_scores(feats, "regional nonprofit music alliance supporting musicians")
    assert scores["a"] > scores["b"] == 0.0


def test_semantic_hooks_for_phase_3(cfg) -> None:
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert [semantic_score(c, (0.3, 0.4, 0.5)) for c in (0.1, 0.35, 0.45, 0.9)] == [0, 1, 2, 3]
    hybrid_cfg = cfg.model_copy(update={"weights": cfg.weights | {"semantic_similarity": 0.25}})
    f = OrgFeatures("x", "X Music Alliance", None, "dmv",
                    mission="Nonprofit alliance for the local music community and careers")
    without = RuleScorer(hybrid_cfg).assess(f)
    with_sem = RuleScorer(hybrid_cfg).assess(f, cosine_value=0.55)
    assert without.criteria["semantic_similarity"].score is None
    assert with_sem.criteria["semantic_similarity"].score == 3
    assert with_sem.coverage > without.coverage


def test_shortlist_respects_quotas_and_requires_a_scrapable_website(assessed, cfg) -> None:
    small = cfg.model_copy(update={"shortlist": cfg.shortlist.model_copy(
        update={"size": 3, "quotas": {"core_peer": 1, "strategic_benchmark": 1,
                                      "capability_analog": 1}})})
    shortlist, needs_url = build_shortlist(list(assessed.values()), small)
    names = {a.key for a in shortlist}
    assert names == {"riverbend music alliance", "lakeside music coalition",
                     "harmony health collective"}
    assert all(a.website for a in shortlist)
    assert all(a.tier != "commercial_platform" for a in shortlist)
    pilot = select_pilot(shortlist, small)
    assert [a.tier for a in pilot] == ["core_peer", "strategic_benchmark", "capability_analog"]
    assert needs_url == []


def test_config_rejects_weights_that_do_not_cover_all_criteria(cfg) -> None:
    data = cfg.model_dump()
    data["weights"].pop("audience_overlap")
    with pytest.raises(ValueError, match="weights"):
        RankingConfig.model_validate(data)


def test_audience_treats_musicians_and_industry_workers_as_primary(cfg) -> None:
    scorer = RuleScorer(cfg)

    def aud(text: str) -> int | None:
        return scorer.audience_overlap(OrgFeatures("k", "K", None, "dmv", audience=text)).score

    assert aud("music industry workers") == 2
    assert aud("musicians") == 2
    assert aud("musicians and music industry professionals") == 3
    assert aud("fans") == 1
    assert aud("people in crisis") == 0


def test_strong_tiers_require_evidence_not_just_absence_of_contradiction(cfg) -> None:
    """A DMV org with a peer model but UNKNOWN audience is not promoted to core_peer."""
    a = RuleScorer(cfg).assess(OrgFeatures(
        "k", "Example Music Coalition", "https://k.example.org", "dmv",
        mission="Member-driven coalition supporting the local music community and careers",
        org_type="music coalition", programs="networking events; advocacy; showcases"))
    assert a.criteria["audience_overlap"].score is None
    assert a.tier != "core_peer"


def test_relief_funds_are_capability_analogs_not_whole_org_peers(cfg) -> None:
    a = RuleScorer(cfg).assess(OrgFeatures(
        "f", "Example Musicians Relief Fund", "https://f.example.org", "national",
        mission="Gives emergency grants to working musicians dealing with medical hardship",
        audience="musicians and music-industry professionals",
        org_type="hardship grant fund", programs="emergency grants; health expense relief funds"))
    assert a.tier == "capability_analog"


def test_peer_model_comes_from_what_an_org_does_not_its_name(cfg) -> None:
    a = RuleScorer(cfg).assess(OrgFeatures(
        "h", "Example Health Alliance", "https://h.example.org", "national",
        mission="Helps music workers find affordable healthcare and counseling",
        audience="musicians and music industry workers", org_type="health navigation nonprofit",
        programs="insurance navigation; mental health referrals"))
    assert a.peer_model_terms == []
    assert a.tier == "capability_analog"


def test_direct_aid_programs_mark_a_funding_specialist(cfg) -> None:
    a = RuleScorer(cfg).assess(OrgFeatures(
        "v", "Example Venue Fund", "https://v.example.org", "us_regional",
        mission="Nonprofit that keeps grassroots concert halls open",
        audience="independent venues and artists", org_type="venue-support foundation",
        programs="operating grants for small rooms; policy work"))
    assert a.tier == "capability_analog"


def test_a_provider_network_is_a_service_not_a_peer_model(cfg) -> None:
    a = RuleScorer(cfg).assess(OrgFeatures(
        "b", "Example Care Line", "https://b.example.org", "national",
        mission="Links touring crews to a network of licensed therapists",
        audience="musicians and music industry workers", org_type="mental health nonprofit",
        programs="therapy referrals; wellness resources"))
    assert a.peer_model_terms == []
    assert a.tier == "capability_analog"


def test_dmvma_related_records_are_flagged_for_exclusion() -> None:
    from dmvma_intel.ranking import needs_dmvma_clarification

    assert needs_dmvma_clarification([{"field": "self_reference", "note": "x"}])
    assert not needs_dmvma_clarification([{"field": "website", "values": []}])
    assert not needs_dmvma_clarification(None)
