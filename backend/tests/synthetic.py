"""Synthetic workbook + profile fixtures. All organizations are fictional; all URLs use
reserved example domains. Real inventory data must never appear in tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl

from dmvma_intel.ingest import (
    EVIDENCE_COLUMNS,
    EVIDENCE_SHEET,
    INVENTORY_COLUMNS,
    INVENTORY_SHEET,
)

U = "Unknown"


def inv(name: str, **fields: Any) -> dict[str, Any]:
    row = {key: U for key in INVENTORY_COLUMNS.values()}
    row["name"] = name
    row.update(fields)
    return row


def ev(canonical: str, **fields: Any) -> dict[str, Any]:
    row = {key: U for key in EVIDENCE_COLUMNS.values()}
    row.update(canonical=canonical, raw_name=canonical, source_title="Synthetic source",
               source_url="https://example.org/source")
    row.update(fields)
    return row


INVENTORY = [
    inv("Riverbend Music Alliance (RMA)",
        website="https://www.riverbend-music.example.org/about?utm_source=chatgpt.com",
        geography="Washington, DC",
        mission="Nonprofit alliance connecting the regional music community and supporting "
                "long-term artist careers through professional development",
        audience="musicians, music industry professionals, venues",
        org_type="nonprofit music service organization",
        programs="showcase concerts; professional development workshops; wellness resource "
                 "directory; mentorship",
        strategies="membership | sponsorship",
        prior_classification="Prior label A", prior_category="Prior category: peer",
        prior_overlap_notes="Very relevant to DMVMA", research_date="2026-11-03"),
    inv("Lakeside Music Coalition",
        website="lakeside-music.example.org", geography="Halifax, NS, Canada",
        mission="Coalition of local music businesses and players running advocacy campaigns, "
                "networking nights and an annual conference",
        audience="artists, music professionals",
        org_type="music industry association",
        programs="conferences; networking events; artist development; advocacy",
        prior_category="Prior category: benchmark"),
    inv("Harmony Health Collective",
        website="https://harmonyhealth.example.org", geography="nationwide",
        mission="Nonprofit helping music workers find affordable healthcare and counseling",
        audience="music workers and musicians", org_type="nonprofit health navigator",
        programs="healthcare navigation; insurance enrollment; mental health referrals",
        prior_category="Prior category: analog"),
    inv("Gigstream App", geography=U,
        mission="Software platform for booking gigs and selling tickets online",
        audience="venues and bands", org_type="music booking platform company",
        programs="booking; ticketing", prior_category="Prior category: platform"),
    inv("Unknown Lead", prior_category="Prior category: lead"),
    inv("Crisis Line Example", geography="US",
        mission="National hotline offering free confidential counseling",
        audience="anyone in distress", org_type="support hotline",
        programs="phone and text support line; crisis counseling",
        prior_category="Prior category: partner"),
    inv("Capital Symphony Orchestra", website="https://capitalsymphony.example.org",
        geography="Maryland", mission="Symphony orchestra presenting classical concerts",
        audience="concertgoers", org_type="orchestra",
        programs="concert series; youth education",
        prior_category="Prior category: regional"),
    inv("Members Discount Partner", website="https://discounts.example.com",
        audience="DMVMA member discount program | studio clients",
        mission="Discounted rehearsal space for musicians", org_type="rehearsal studio business",
        programs="rehearsal rooms", prior_category="Prior category: partner"),
]

EVIDENCE = [
    ev("Riverbend Music Alliance (RMA)", raw_name="Riverbend Music Alliance",
       website="https://riverbend-music.example.org", source_url="https://doc-page-12"),
    ev("Riverbend Music Alliance (RMA)", aliases="RMA / River Bend MA",
       research_date="2026-11-03"),
    ev("Harmony Health Collective", website="https://harmonyhealth.example.com"),
    ev("Lakeside Music Coalition"),
    ev("Ghost Org"),
]


def make_workbook(path: Path, inventory: list[dict[str, Any]] | None = None,
                  evidence: list[dict[str, Any]] | None = None,
                  drop_inventory_column: str | None = None) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = INVENTORY_SHEET
    headers = [h for h in INVENTORY_COLUMNS if h != drop_inventory_column]
    ws.append(headers)
    for row in inventory if inventory is not None else INVENTORY:
        ws.append([row.get(INVENTORY_COLUMNS[h]) for h in headers])
    es = wb.create_sheet(EVIDENCE_SHEET)
    es.append(list(EVIDENCE_COLUMNS))
    for row in evidence if evidence is not None else EVIDENCE:
        es.append([row.get(k) for k in EVIDENCE_COLUMNS.values()])
    wb.create_sheet("Read me").append(["Topic", "Notes"])
    wb.save(path)
    return path


PROFILE_TOML = """
version = "test"
organization = "Synthetic Alliance"
service_area = "Test region"
mission_summary = "Synthetic mission"
audiences = ["musicians"]
operating_model = "volunteer nonprofit"
scale = "small"
reference_text = "regional nonprofit music alliance supporting musicians careers showcases wellness"
provisional_pilot_candidates = ["Riverbend Music Alliance", "Lakeside Music Coalition"]
""" + "".join(
    f'\n[capabilities.{area}]\nsummary = "s"\n'
    for area in ("artist_access_development", "funding_resilience", "local_promotion_events",
                 "wellness_accessibility", "digital_utility_trust", "marketing_outreach",
                 "partnerships", "volunteer_sustainability")
)
