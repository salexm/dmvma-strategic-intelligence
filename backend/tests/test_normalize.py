"""Normalisation tests. All names, URLs and locations are invented examples."""

from __future__ import annotations

import pytest

from dmvma_intel.normalize import (
    clean_text,
    normalize_name,
    normalize_url,
    parenthetical_aliases,
    resolve_website,
    split_multi,
)
from dmvma_intel.ranking import load_ranking_config


@pytest.mark.parametrize("value", [None, "", "  ", "Unknown", "UNKNOWN", "n/a", "TBD", "-"])
def test_placeholders_become_unknown(value) -> None:
    assert clean_text(value) is None


def test_clean_text_normalises_unicode_and_whitespace() -> None:
    assert clean_text("  Example’s   Hub \n") == "Example's Hub"


def test_split_multi_dedupes_case_insensitively_and_drops_unknown() -> None:
    assert split_multi("A | b | a | Unknown |  B ") == ["A", "b"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Example’s Music Lab (EML)", "examples music lab"),
        ("The Foo & Bar Collective, Inc.", "foo and bar collective"),
        ("Songs for Good (VA chapters)", "songs for good"),
        ("  Rhymes   Beats & Life ", "rhymes beats and life"),
    ],
)
def test_normalize_name(raw: str, expected: str) -> None:
    assert normalize_name(raw) == expected


def test_parenthetical_aliases() -> None:
    assert parenthetical_aliases("Lakeside Example Coalition (LEC)") == ["LEC"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.Example.org/about/?utm_source=chatgpt.com#team",
         "https://www.example.org/about"),
        ("example.org", "https://example.org"),
        ("http://example.org/page?id=7&utm_medium=x&fbclid=abc", "http://example.org/page?id=7"),
        ("https://example.org:443//a//b/", "https://example.org/a/b"),
        ("Unknown", None),
        ("not a url", None),
    ],
)
def test_normalize_url(raw: str, expected: str | None) -> None:
    assert normalize_url(raw) == expected


def test_same_domain_deep_links_collapse_to_site_root() -> None:
    site = resolve_website("https://www.example.org/report.pdf | https://www.example.org/about")
    assert site.website_url == "https://www.example.org"
    assert site.domain == "example.org"
    assert site.conflict is False


def test_different_domains_are_a_visible_conflict_not_resolved() -> None:
    site = resolve_website("https://example.org | https://example.com/?utm_source=chatgpt.com")
    assert site.conflict is True
    assert site.website_url == "https://example.org"  # first recorded kept as primary
    assert site.tracking_stripped is True
    assert len(site.all_urls) == 2


def test_social_only_website_is_flagged() -> None:
    site = resolve_website("https://www.facebook.com/ExampleFund/?locale=xx_XX")
    assert site.social_only is True
    assert "locale" not in (site.website_url or "")


@pytest.fixture(scope="module")
def gazetteer():
    return load_ranking_config().gazetteer()


@pytest.mark.parametrize(
    ("raw", "scope"),
    [
        ("Washington, DC", "dmv"),
        ("Fairfax, Virginia, USA", "dmv"),
        ("West Virginia", "us_regional"),
        ("Halifax, NS, Canada", "international"),
        ("nationwide", "national"),
        ("United States; some DC partners", "national"),  # earliest term wins
        ("Denver, CO", "us_regional"),
        ("DMV region (online)", "dmv"),
        ("Unknown", "unknown"),
    ],
)
def test_geography_scope(gazetteer, raw: str, scope: str) -> None:
    assert gazetteer.resolve(raw).scope == scope


def test_unrecognised_geography_is_unknown_and_reported(gazetteer) -> None:
    geo = gazetteer.resolve("touring crews")
    assert geo.scope == "unknown"
    assert geo.unrecognized == ["touring crews"]


def test_conflicting_geography_kept_visible(gazetteer) -> None:
    geo = gazetteer.resolve("Washington, DC (events) | Montreal, QC, Canada (placeholder)")
    assert geo.scope == "dmv"
    assert geo.conflict is True


def test_planned_or_placeholder_values_are_deprioritised(gazetteer) -> None:
    geo = gazetteer.resolve("Richmond chapter launching next year | Denver; national programs")
    assert geo.scope == "us_regional"
    assert geo.conflict is True


@pytest.mark.parametrize("raw", ["Herndon, VA", "Towson, MD", "MD"])
def test_state_abbreviations_resolve_to_dmv(gazetteer, raw: str) -> None:
    assert gazetteer.resolve(raw).scope == "dmv"


def test_coverage_beats_distant_headquarters(gazetteer) -> None:
    assert gazetteer.resolve("Seattle, WA | national").scope == "national"
