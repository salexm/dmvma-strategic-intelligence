from __future__ import annotations

import pytest

from dmvma_intel.ingest import (
    WorkbookFormatError,
    build_records,
    read_workbook,
    sha256_file,
)
from dmvma_intel.ranking import load_ranking_config

from .synthetic import EVIDENCE, INVENTORY, inv, make_workbook


@pytest.fixture(scope="module")
def gazetteer():
    return load_ranking_config().gazetteer()


@pytest.fixture
def built(tmp_path, gazetteer):
    path = make_workbook(tmp_path / "synthetic.xlsx")
    raw = read_workbook(path)
    records, report = build_records(raw, gazetteer)
    return path, raw, {r.normalized_name: r for r in records}, report


def test_reads_all_rows_and_never_modifies_the_workbook(built) -> None:
    path, raw, records, report = built
    assert raw.sha256 == sha256_file(path)
    assert report.inventory_rows == len(INVENTORY)
    assert report.evidence_rows == len(EVIDENCE)
    assert report.organizations == len(INVENTORY)


def test_evidence_is_linked_to_organizations_with_provenance(built) -> None:
    _, _, records, report = built
    rma = records["riverbend music alliance"]
    assert len(rma.source_records) == 2
    assert report.evidence_linked == 4
    assert report.evidence_unmatched == ["Ghost Org"]
    assert report.placeholder_source_links == 1
    assert any(s["placeholder_source_url"] for s in rma.source_records)


def test_aliases_merge_acronyms_source_names_and_evidence_aliases(built) -> None:
    rma = built[2]["riverbend music alliance"]
    assert {"RMA", "River Bend MA"} <= set(rma.aliases)
    assert "Riverbend Music Alliance" not in rma.aliases  # same as canonical after normalising


def test_urls_normalised_and_tracking_stripped(built) -> None:
    _, _, records, report = built
    rma = records["riverbend music alliance"]
    assert rma.website_url == "https://www.riverbend-music.example.org"
    assert rma.website_domain == "riverbend-music.example.org"
    assert report.tracking_params_stripped == 1
    assert records["gigstream app"].website_url is None


def test_cross_source_website_conflict_is_recorded_not_resolved(built) -> None:
    harmony = built[2]["harmony health collective"]
    assert harmony.website_url == "https://harmonyhealth.example.org"
    conflict = next(c for c in harmony.data_conflicts if c["field"] == "website_across_sources")
    assert "harmonyhealth.example.com" in conflict["values"]


def test_unknowns_stay_null(built) -> None:
    lead = built[2]["unknown lead"]
    assert (lead.mission, lead.audience, lead.website_url) == (None, None, None)
    assert lead.geo_scope == "unknown"


def test_entries_referencing_dmvma_are_flagged_for_review(built) -> None:
    _, _, records, report = built
    assert report.references_dmvma == ["Members Discount Partner"]
    assert any(c["field"] == "self_reference"
               for c in records["members discount partner"].data_conflicts)


def test_raw_row_preserved_for_provenance(built) -> None:
    rma = built[2]["riverbend music alliance"]
    assert rma.inventory_row["prior_classification"] == "Prior label A"


def test_missing_header_fails_loudly(tmp_path) -> None:
    path = make_workbook(tmp_path / "bad.xlsx", drop_inventory_column="Mission or focus")
    with pytest.raises(WorkbookFormatError, match="Mission or focus"):
        read_workbook(path)


def test_normalised_name_collision_fails_instead_of_merging(tmp_path, gazetteer) -> None:
    rows = [inv("Example Music Hub"), inv("The Example Music Hub, Inc.")]
    raw = read_workbook(make_workbook(tmp_path / "dup.xlsx", rows, []))
    with pytest.raises(ValueError, match="collisions"):
        build_records(raw, gazetteer)


def test_possible_duplicates_reported_for_human_review(tmp_path, gazetteer) -> None:
    rows = [inv("Lakeside Music Coalition", website="https://lakeside.example.org"),
            inv("Lakeside Music Coalition Foundation"),
            inv("Other Org", website="https://lakeside.example.org/events")]
    raw = read_workbook(make_workbook(tmp_path / "near.xlsx", rows, []))
    records, report = build_records(raw, gazetteer)
    signals = {d["signal"] for d in report.possible_duplicates}
    assert signals == {"shared_domain", "similar_name"}
    assert len(records) == 3  # nothing merged automatically


def test_shared_words_alone_are_not_duplicate_candidates(tmp_path, gazetteer) -> None:
    rows = [inv("Example City Health"), inv("Arts Network partners in Example City for Health")]
    raw = read_workbook(make_workbook(tmp_path / "noise.xlsx", rows, []))
    _, report = build_records(raw, gazetteer)
    assert report.possible_duplicates == []
