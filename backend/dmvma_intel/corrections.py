"""Owner-verified corrections to organization records, applied with provenance.

The *schema* is public; the corrections themselves are confidential and live in the
gitignored ``private/org_corrections.toml`` (they can contain registration details or
internal notes). Each correction records who verified it, when, and from which source.

Rules:
- The original inventory value is never lost: a replaced website is appended to
  ``validation.website_history`` with its provenance.
- Applying the same file twice changes nothing (idempotent); ``ingest`` re-applies it after
  every upsert so a re-ingest cannot silently revert a verified correction.
- An owner exclusion marks stored pages as not representative (``excluded_reason`` with an
  ``owner:`` prefix). Snapshots are preserved; they are just not used as evidence.
"""

from __future__ import annotations

import tomllib
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from dmvma_intel.models import Organization, SourcePage
from dmvma_intel.normalize import domain_of, normalize_name, normalize_url
from dmvma_intel.pages import unsafe_reason
from dmvma_intel.profile import PRIVATE_DIR
from dmvma_intel.research import OWNER_PREFIX

DEFAULT_CORRECTIONS_PATH = PRIVATE_DIR / "org_corrections.toml"


class OrgCorrection(BaseModel):
    name: str
    source: str                       # who/what verified it, e.g. "owner research 2026-12-20"
    source_url: str | None = None
    note: str = ""
    website: str | None = None
    operating_status: Literal["active", "historical", "unverified", "unknown"] | None = None
    research_mode: Literal["automated", "manual"] | None = None
    candidate_urls: list[str] = Field(default_factory=list)
    exclude_pages: str | None = None  # reason stored pages are not representative evidence
    # Only pages on this domain are excluded (e.g. the old, wrong site), so pages from a
    # corrected website are never caught by an exclusion meant for the previous one.
    exclude_domain: str | None = None
    verified_on: date | None = None   # when the owner verified this source
    benchmark_role: Literal["supplementary"] | None = None  # benchmark beyond the shortlist
    successor: str | None = None      # organization that took over this one's work
    successor_of: str | None = None

    @field_validator("website", "source_url")
    @classmethod
    def _public_url(cls, value: str | None) -> str | None:
        if value is not None and (unsafe_reason(normalize_url(value)) is not None):
            raise ValueError(f"not a public http(s) URL: {value!r}")
        return value


class Corrections(BaseModel):
    version: str
    recorded_by: str
    recorded_at: date
    org: list[OrgCorrection]


class CorrectionError(ValueError):
    pass


def load_corrections(path: Path = DEFAULT_CORRECTIONS_PATH) -> Corrections | None:
    if not path.exists():
        return None
    with path.open("rb") as fh:
        return Corrections.model_validate(tomllib.load(fh))


def apply_corrections(session: Session, corrections: Corrections,
                      now: datetime) -> list[dict[str, Any]]:
    """Apply every correction; returns a list of the fields actually changed per org."""
    keys = {normalize_name(c.name): c for c in corrections.org}
    orgs = {o.normalized_name: o for o in session.scalars(
        select(Organization).where(Organization.normalized_name.in_(list(keys))))}
    missing = [c.name for k, c in keys.items() if k not in orgs]
    if missing:
        raise CorrectionError(f"Corrections name unknown organizations: {missing}")
    report = []
    for key, c in keys.items():
        org = orgs[key]
        changed = _apply_one(session, org, c, corrections, now)
        report.append({"org": org.canonical_name, "changed": changed})
    session.flush()
    return report


def _apply_one(session: Session, org: Organization, c: OrgCorrection, corr: Corrections,
               now: datetime) -> list[str]:
    validation = dict(org.validation or {})
    changed: list[str] = []
    provenance = {"source": c.source, "source_url": c.source_url, "note": c.note,
                  "verified_on": (c.verified_on or corr.recorded_at).isoformat(),
                  "recorded_by": corr.recorded_by, "recorded_at": corr.recorded_at.isoformat(),
                  "corrections_version": corr.version}

    if c.website is not None:
        new = normalize_url(c.website)
        if new != org.website_url:
            history = list(validation.get("website_history") or [])
            if org.website_url and all(h.get("url") != org.website_url for h in history):
                history.append({"url": org.website_url, "replaced_at": now.isoformat(),
                                "replaced_by": new, **provenance})
            validation["website_history"] = history
            org.website_url, org.website_domain = new, domain_of(new)
            changed.append("website")
    for field in ("operating_status", "research_mode"):
        value = getattr(c, field)
        if value is not None and getattr(org, field) != value:
            setattr(org, field, value)
            changed.append(field)
    if c.candidate_urls:
        site = domain_of(org.website_url)
        urls = []
        for raw in c.candidate_urls:
            url = normalize_url(raw)
            if url is None or unsafe_reason(url) or domain_of(url) != site:
                raise CorrectionError(f"{org.canonical_name}: candidate {raw!r} is not a public "
                                      f"page on the organization's own site ({site})")
            # Keep the URL exactly as verified (e.g. a trailing slash some servers need);
            # selection normalizes it for matching, the scraper requests it as given.
            urls.append(raw.strip())
        if validation.get("candidate_urls") != urls:
            validation["candidate_urls"] = urls
            changed.append("candidate_urls")
    for field in ("benchmark_role", "successor", "successor_of"):
        value = getattr(c, field)
        if value is not None and validation.get(field) != value:
            validation[field] = value
            changed.append(field)
    if c.exclude_pages:
        reason = f"{OWNER_PREFIX} {c.exclude_pages}"[:200]
        pages = session.scalars(select(SourcePage).where(SourcePage.org_id == org.id)).all()
        hit = [p for p in pages if (c.exclude_domain is None
                                    or domain_of(p.url) == c.exclude_domain.removeprefix("www."))
               and p.excluded_reason != reason]
        for page in hit:
            page.excluded_reason = reason
        if hit:
            changed.append(f"excluded {len(hit)} stored page(s)")

    entries = {e.get("key"): e for e in validation.get("corrections") or []}
    entry_key = f"{corr.version}:{normalize_name(c.name)}"
    entry = {"key": entry_key, **provenance,
             "fields": {k: v for k, v in c.model_dump().items()
                        if k not in ("name", "source", "source_url", "note") and v}}
    entry["fields"] = {k: (v.isoformat() if isinstance(v, date) else v)
                       for k, v in entry["fields"].items()}
    if entries.get(entry_key) != entry:
        entries[entry_key] = entry
        validation["corrections"] = list(entries.values())
        changed.append("provenance")
    if validation != (org.validation or {}):
        org.validation = validation  # reassign: JSONB columns are not mutation-tracked
    return changed
