"""Preprocessing, chunking, pooling and hybrid scoring (pure functions, synthetic text)."""

from __future__ import annotations

import math

import pytest

from dmvma_intel.config import load_app_config, load_research_config
from dmvma_intel.ranking import OrgFeatures, RuleScorer, cosine, load_ranking_config
from dmvma_intel.semantic import (
    chunk_hash,
    chunk_text,
    clean_lines,
    estimate_tokens,
    hybrid_config,
    mean_pool,
    preprocess_pages,
    worst_case_tokens,
)

ECFG = load_research_config().embedding


def test_clean_lines_strips_markup_links_images_and_urls() -> None:
    md = ("# Our Mission\n![logo](https://cdn.example.org/logo.png)\n"
          "We support [local musicians](https://a.example.org/artists) across the region.\n"
          "Visit https://a.example.org/x today <b>now</b>\n* Workshops for artists\n")
    assert clean_lines(md) == ["Our Mission",
                               "We support local musicians across the region.",
                               "Visit today now", "Workshops for artists"]


def test_boilerplate_repeated_across_pages_and_short_lines_are_removed() -> None:
    footer = "Sign up for our newsletter to hear about upcoming shows"
    pages = [f"Home\nWe run monthly songwriter showcases downtown.\n{footer}",
             f"About\nFounded by working musicians who wanted a stronger scene.\n{footer}"]
    out = preprocess_pages(pages, min_line_words=3)
    assert out == ["We run monthly songwriter showcases downtown.",
                   "Founded by working musicians who wanted a stronger scene."]


def test_single_page_keeps_its_lines() -> None:
    assert preprocess_pages(["one two three four"], 3) == ["one two three four"]


def test_chunking_respects_the_token_budget_and_is_deterministic() -> None:
    text = "\n".join(f"Paragraph {i} describes a synthetic music program in some detail."
                     for i in range(200))
    chunks = chunk_text(text, max_tokens=100, chars_per_token=3.0)
    assert chunks == chunk_text(text, max_tokens=100, chars_per_token=3.0)
    assert all(len(c) <= 300 for c in chunks)
    assert "".join(chunks).replace("\n", "") == text.replace("\n", "")  # nothing lost


def test_overlong_lines_split_at_sentence_then_word_boundaries() -> None:
    sentence = "Musicians meet monthly to share resources. "
    chunks = chunk_text(sentence * 50 + "x" * 1000, max_tokens=50, chars_per_token=3.0)
    assert all(len(c) <= 150 for c in chunks)
    assert chunks[0].startswith("Musicians meet monthly")


def test_token_estimate_is_conservative() -> None:
    text = "a" * 4000  # ≈1000 real tokens for English text
    assert estimate_tokens(text, 3.0) == 1334 > 1000
    assert estimate_tokens("", 3.0) == 1


def test_chunk_hash_depends_on_preprocessing_version() -> None:
    assert chunk_hash("same text", "prep-v1") != chunk_hash("same text", "prep-v2")


def test_worst_case_tokens_is_bounded_by_chunk_cap() -> None:
    per_org = min(ECFG.max_chunks_per_org * ECFG.max_chunk_tokens,
                  ECFG.pages_per_org * math.ceil(24000 / ECFG.chars_per_token))
    assert worst_case_tokens(31, ECFG, 24000) == 31 * per_org == 31 * 12800


def test_mean_pool_is_weighted_and_normalized() -> None:
    pooled = mean_pool([[1.0, 0.0], [0.0, 1.0]], [3.0, 1.0])
    assert math.isclose(sum(x * x for x in pooled), 1.0)
    assert pooled[0] == pytest.approx(3 / math.sqrt(10))
    with pytest.raises(ValueError):
        mean_pool([[1.0, 0.0], [1.0]], [1.0, 1.0])
    with pytest.raises(ValueError):
        mean_pool([], [])


# --- Hybrid scoring ------------------------------------------------------------------------------

FEATURES = OrgFeatures(
    key="riverbend music alliance", name="Riverbend Music Alliance",
    website="https://riverbend.example.org", geo_scope="dmv",
    mission="Nonprofit alliance connecting the regional music community and supporting "
            "artist careers through professional development",
    audience="musicians and music industry professionals", org_type="nonprofit alliance",
    programs="showcases; workshops; mentorship")


def _hybrid_scorer() -> RuleScorer:
    return RuleScorer(hybrid_config(load_ranking_config(), load_research_config().hybrid))


def test_hybrid_config_leaves_rules_v2_untouched() -> None:
    base = load_ranking_config()
    hybrid = hybrid_config(base, load_research_config().hybrid)
    assert base.weights["semantic_similarity"] == 0 and base.version == "rules-v2"
    assert hybrid.weights["semantic_similarity"] > 0 and hybrid.version.startswith("hybrid")
    assert {k: v for k, v in hybrid.weights.items() if k != "semantic_similarity"} == {
        k: v for k, v in base.weights.items() if k != "semantic_similarity"}


def test_semantic_similarity_shifts_the_score_and_is_explained() -> None:
    scorer = _hybrid_scorer()
    high, low = scorer.assess(FEATURES, 0.62), scorer.assess(FEATURES, 0.12)
    assert high.criteria["semantic_similarity"].score == 3
    assert low.criteria["semantic_similarity"].score == 0  # a measured low similarity
    assert high.ranking_score > low.ranking_score
    assert high.criteria["semantic_similarity"].evidence == {"cosine": ["0.620"]}


def test_missing_embedding_is_unknown_not_zero() -> None:
    scorer = _hybrid_scorer()
    unknown, zero = scorer.assess(FEATURES, None), scorer.assess(FEATURES, 0.0)
    assert unknown.criteria["semantic_similarity"].score is None
    assert "semantic_similarity" in unknown.unknown_criteria()
    assert unknown.coverage < zero.coverage  # missing evidence lowers coverage instead
    # Unknown excludes the criterion from the mean; a real 0 pulls the raw score down.
    assert unknown.raw_score > zero.raw_score


def test_cosine_of_identical_and_orthogonal_vectors() -> None:
    assert cosine([1.0, 2.0], [1.0, 2.0]) == pytest.approx(1.0)
    assert cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)


def test_embedding_model_and_price_are_configured() -> None:
    app = load_app_config()
    assert app.models.embedding in app.pricing
    assert app.pricing[app.models.embedding].input == pytest.approx(0.02)
