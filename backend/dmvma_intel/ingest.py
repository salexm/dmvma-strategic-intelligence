"""Workbook ingestion: read → normalise → link provenance → report → idempotent upsert.

The source workbook is opened read-only and its SHA-256 is checked before and after
reading, so ingestion provably never modifies the raw input.
"""

from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import openpyxl
from sqlalchemy import literal_column, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dmvma_intel.models import Organization
from dmvma_intel.normalize import (
    Gazetteer,
    clean_text,
    normalize_name,
    normalize_url,
    parenthetical_aliases,
    resolve_website,
    split_multi,
)

INVENTORY_SHEET = "Organization inventory"
EVIDENCE_SHEET = "Source evidence"

# Header contract: source header -> internal key. Ingestion fails loudly if any is missing.
INVENTORY_COLUMNS = {
    "Organization name": "name",
    "Other names or source labels": "other_names",
    "Official website URL (from prior sources)": "website",
    "Geographic location or coverage (as recorded)": "geography",
    "Mission or focus": "mission",
    "Target audience": "audience",
    "Organization type (as described)": "org_type",
    "Existing competitor classification (source label)": "prior_classification",
    "Primary inventory category": "prior_category",
    "Other inventory categories": "prior_other_categories",
    "Known programs and services": "programs",
    "Previously identified strategies": "strategies",
    "Areas of overlap with DMVMA": "prior_overlap_notes",
    "Existing research findings / caveats": "prior_findings",
    "Source references": "source_references",
    "Date of previous research or source note": "research_date",
}
EVIDENCE_COLUMNS = {
    "Canonical organization": "canonical",
    "Name": "raw_name",
    "Website": "website",
    "Geography": "geography",
    "Mission": "mission",
    "Audience": "audience",
    "Org Type": "org_type",
    "Classification": "prior_classification",
    "Category": "prior_category",
    "Programs": "programs",
    "Strategies": "strategies",
    "Overlap": "prior_overlap_notes",
    "Findings": "prior_findings",
    "Source Title": "source_title",
    "Source Url": "source_url",
    "Source Locator": "source_locator",
    "Research Date": "research_date",
    "Aliases": "aliases",
}

_PLACEHOLDER_SOURCE = re.compile(r"^https?://doc-page-\d+", re.I)
_REFERENCES_DMVMA = re.compile(r"\bdmvma\b|dmv music alliance", re.I)


class WorkbookFormatError(ValueError):
    """The workbook no longer matches the expected header contract."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_safe(value: Any) -> Any:
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    return value


def _read_sheet(wb: Any, sheet: str, columns: dict[str, str]) -> list[dict[str, Any]]:
    if sheet not in wb.sheetnames:
        raise WorkbookFormatError(f"Missing worksheet {sheet!r}; found {wb.sheetnames}")
    rows = wb[sheet].iter_rows(values_only=True)
    header = [clean_text(h) for h in next(rows)]
    missing = [h for h in columns if h not in header]
    if missing:
        raise WorkbookFormatError(f"{sheet!r} is missing columns: {missing}")
    index = {columns[h]: header.index(h) for h in columns}
    out = []
    for row in rows:
        if row is None or all(v is None for v in row):
            continue
        out.append({key: _json_safe(row[i]) if i < len(row) else None
                    for key, i in index.items()})
    return out


@dataclass
class RawWorkbook:
    inventory: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    sha256: str


def read_workbook(path: Path) -> RawWorkbook:
    before = sha256_file(path)
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        inventory = _read_sheet(wb, INVENTORY_SHEET, INVENTORY_COLUMNS)
        evidence = _read_sheet(wb, EVIDENCE_SHEET, EVIDENCE_COLUMNS)
    finally:
        wb.close()
    if sha256_file(path) != before:  # defence in depth: raw inputs are immutable
        raise RuntimeError(f"{path.name} changed while being read")
    return RawWorkbook(inventory, evidence, before)


# --- Normalised records ------------------------------------------------------------------


@dataclass
class OrgRecord:
    canonical_name: str
    normalized_name: str
    aliases: list[str]
    website_url: str | None
    website_domain: str | None
    location_raw: str | None
    geo_scope: str
    org_type: str | None
    mission: str | None
    audience: str | None
    programs: str | None
    inventory_category: str | None
    inventory_classification: str | None
    inventory_row: dict[str, Any]
    source_records: list[dict[str, Any]] = field(default_factory=list)
    data_conflicts: list[dict[str, Any]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


@dataclass
class IngestReport:
    workbook_sha256: str
    inventory_rows: int = 0
    evidence_rows: int = 0
    organizations: int = 0
    evidence_linked: int = 0
    evidence_unmatched: list[str] = field(default_factory=list)
    unknown_rate: dict[str, float] = field(default_factory=dict)
    multi_valued_cells: dict[str, int] = field(default_factory=dict)
    website_missing: int = 0
    website_conflicts: list[str] = field(default_factory=list)
    tracking_params_stripped: int = 0
    social_only_websites: list[str] = field(default_factory=list)
    invalid_urls: list[str] = field(default_factory=list)
    geo_scope_counts: dict[str, int] = field(default_factory=dict)
    geo_conflicts: list[str] = field(default_factory=list)
    geo_unrecognized_values: list[str] = field(default_factory=list)
    placeholder_source_links: int = 0
    research_date_missing: int = 0
    references_dmvma: list[str] = field(default_factory=list)
    duplicate_name_collisions: list[list[str]] = field(default_factory=list)
    possible_duplicates: list[dict[str, Any]] = field(default_factory=list)
    prior_category_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _join(value: Any) -> str | None:
    parts = split_multi(value)
    return " | ".join(parts) if parts else None


def build_records(raw: RawWorkbook, gazetteer: Gazetteer) -> tuple[list[OrgRecord], IngestReport]:
    report = IngestReport(workbook_sha256=raw.sha256, inventory_rows=len(raw.inventory),
                          evidence_rows=len(raw.evidence))

    # Field quality over the inventory sheet.
    for key in INVENTORY_COLUMNS.values():
        values = [r.get(key) for r in raw.inventory]
        report.unknown_rate[key] = round(
            sum(clean_text(v) is None for v in values) / max(1, len(values)), 3)
        report.multi_valued_cells[key] = sum("|" in str(v) for v in values if v)

    evidence_by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in raw.evidence:
        evidence_by_name[normalize_name(str(row.get("canonical") or ""))].append(row)

    records: list[OrgRecord] = []
    by_key: dict[str, list[str]] = defaultdict(list)
    for row in raw.inventory:
        name = clean_text(row.get("name"))
        if not name:
            continue
        key = normalize_name(name)
        by_key[key].append(name)
        site = resolve_website(row.get("website"))
        raw_site_parts = split_multi(row.get("website"))
        report.invalid_urls += [p for p in raw_site_parts if normalize_url(p) is None]
        geo = gazetteer.resolve(row.get("geography"))
        evidence = evidence_by_name.get(key, [])

        conflicts: list[dict[str, Any]] = []
        flags: list[str] = []
        if site.conflict:
            conflicts.append({"field": "website", "values": site.all_urls})
            report.website_conflicts.append(name)
        if site.tracking_stripped:
            report.tracking_params_stripped += 1
        if site.website_url is None:
            report.website_missing += 1
        elif site.social_only:
            flags.append("social_only_website")
            report.social_only_websites.append(name)
        if geo.conflict:
            conflicts.append({"field": "geography", "values": geo.values,
                              "scopes": geo.value_scopes})
            report.geo_conflicts.append(name)
        report.geo_unrecognized_values += geo.unrecognized
        evidence_sites = {normalize_url(e.get("website")) for e in evidence} - {None}
        evidence_domains = {resolve_website(u).domain for u in evidence_sites}
        if site.domain and evidence_domains - {site.domain}:
            conflicts.append({"field": "website_across_sources",
                              "values": sorted(d for d in evidence_domains if d)})
        descriptive = " ".join(str(row.get(k) or "") for k in ("mission", "audience", "org_type"))
        if _REFERENCES_DMVMA.search(descriptive):
            flags.append("references_dmvma")
            report.references_dmvma.append(name)
            conflicts.append({"field": "self_reference",
                              "note": "descriptive text references DMVMA; review whether this "
                                      "is a DMVMA program or member-benefit entry"})
        if clean_text(row.get("research_date")) is None:
            report.research_date_missing += 1

        aliases = list(dict.fromkeys(
            split_multi(row.get("other_names"))
            + parenthetical_aliases(name)
            + [a.strip() for e in evidence for a in re.split(r"[|/]", str(e.get("aliases") or ""))
               if clean_text(a)]
            + [str(e["raw_name"]).strip() for e in evidence if e.get("raw_name")]
        ))
        aliases = [a for a in aliases if normalize_name(a) != key]

        source_records = []
        for e in evidence:
            src = {k: v for k, v in e.items() if k != "canonical"}
            source_url = str(e.get("source_url") or "")
            src["placeholder_source_url"] = bool(_PLACEHOLDER_SOURCE.match(source_url))
            report.placeholder_source_links += src["placeholder_source_url"]
            source_records.append(src)
        report.evidence_linked += len(evidence)

        records.append(OrgRecord(
            canonical_name=name,
            normalized_name=key,
            aliases=aliases,
            website_url=site.website_url,
            website_domain=site.domain,
            location_raw=_join(row.get("geography")),
            geo_scope=geo.scope,
            org_type=_join(row.get("org_type")),
            mission=_join(row.get("mission")),
            audience=_join(row.get("audience")),
            programs=_join(row.get("programs")),
            inventory_category=clean_text(row.get("prior_category")),
            inventory_classification=clean_text(row.get("prior_classification")),
            inventory_row=dict(row),
            source_records=source_records,
            data_conflicts=conflicts,
            flags=flags,
        ))

    known_keys = set(by_key)
    report.evidence_unmatched = sorted(
        {str(r.get("canonical")) for r in raw.evidence
         if normalize_name(str(r.get("canonical") or "")) not in known_keys})
    report.duplicate_name_collisions = [names for names in by_key.values() if len(names) > 1]
    report.possible_duplicates = find_possible_duplicates(records)
    report.organizations = len(records)
    report.geo_scope_counts = dict(Counter(r.geo_scope for r in records))
    report.prior_category_counts = dict(Counter(r.inventory_category or "unknown" for r in records))
    report.geo_unrecognized_values = sorted(set(report.geo_unrecognized_values))
    if report.duplicate_name_collisions:
        raise ValueError(f"Normalised-name collisions need review: "
                         f"{report.duplicate_name_collisions}")
    return records, report


def find_possible_duplicates(records: list[OrgRecord]) -> list[dict[str, Any]]:
    """Candidate duplicates for HUMAN review. Never merged automatically.

    Signals: shared website domain, very similar names (ratio >= 0.9), or one multi-word
    name appearing as a phrase inside another (e.g. 'X Hub' vs 'X Hub Foundation').
    A shared domain alone is reported, not merged.
    """
    out: list[dict[str, Any]] = []
    by_domain: dict[str, list[str]] = defaultdict(list)
    for r in records:
        if r.website_domain:
            by_domain[r.website_domain].append(r.canonical_name)
    for domain, names in by_domain.items():
        if len(names) > 1:
            out.append({"signal": "shared_domain", "domain": domain, "names": names})
    for i, a in enumerate(records):
        for b in records[i + 1:]:
            ratio = difflib.SequenceMatcher(None, a.normalized_name, b.normalized_name).ratio()
            short, long_ = sorted((a.normalized_name, b.normalized_name), key=len)
            # Contiguous phrase of 2+ words, e.g. "x music hub" inside "x music hub foundation".
            contained = (len(short.split()) >= 2
                         and f" {short} " in f" {long_} ")
            if ratio >= 0.9 or contained:
                out.append({"signal": "similar_name", "ratio": round(ratio, 3),
                            "names": [a.canonical_name, b.canonical_name]})
    return out


# --- Persistence ------------------------------------------------------------------------------

# Columns owned by ingestion. Ranking fields, tiers, pilot flags and validation results are
# owned by later steps and are deliberately NOT overwritten on re-ingest.
_INGEST_COLUMNS = (
    "canonical_name", "aliases", "website_url", "website_domain", "location_raw", "geo_scope",
    "org_type", "mission", "audience", "programs", "inventory_category",
    "inventory_classification", "inventory_row", "source_records", "data_conflicts",
)


def upsert_organizations(session: Session, records: list[OrgRecord]) -> dict[str, int]:
    """Idempotent upsert keyed on normalized_name. Returns inserted/updated counts."""
    if not records:
        return {"inserted": 0, "updated": 0}
    values = [{c: getattr(r, c) for c in ("normalized_name", *_INGEST_COLUMNS)} for r in records]
    stmt = insert(Organization).values(values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Organization.normalized_name],
        set_={c: stmt.excluded[c] for c in _INGEST_COLUMNS}
        | {"updated_at": stmt.excluded.updated_at},
    )
    # Postgres idiom: xmax = 0 only for rows freshly inserted by this statement.
    rows = session.execute(stmt.returning(literal_column("(xmax = 0)").label("inserted"))).all()
    inserted = sum(1 for r in rows if r.inserted)
    return {"inserted": inserted, "updated": len(rows) - inserted}


def ensure_reference_org(session: Session, name: str, website: str | None) -> Organization:
    """The DMVMA row (is_reference) used as the benchmark baseline; excluded from ranking."""
    key = normalize_name(name)
    org = session.scalar(select(Organization).where(Organization.normalized_name == key))
    if org is None:
        org = Organization(canonical_name=name, normalized_name=key, geo_scope="dmv")
        session.add(org)
    org.is_reference = True
    org.website_url = normalize_url(website) if website else org.website_url
    session.flush()
    return org
