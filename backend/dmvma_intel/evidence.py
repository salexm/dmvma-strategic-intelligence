"""Phase 5 evidence gate: which findings may be used, and what may be said with them.

``review.approved_findings()`` is the only input. This module then

- re-checks integrity: the approval still refers to this exact content, the excerpt still sits
  at its stored position in the stored page, and the page text is unchanged;
- turns the reviewer's ``Q-…`` tags into machine rules (config/benchmark.toml). It fails
  closed: an unknown or malformed tag, or a free-text note without tags, excludes the finding
  instead of being guessed at;
- groups duplicates so that each fact counts once;
- exposes only safe text: ``statement`` hides amounts whose currency is unknown, and
  ``metrics`` drops any figure that is unrelated to the approved claim.

Nothing here writes to findings or reviews.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from dmvma_intel.config import BenchmarkConfig, TagRule
from dmvma_intel.models import (
    ContentSnapshot,
    Finding,
    FindingEvidence,
    FindingLink,
    FindingReview,
    Organization,
)
from dmvma_intel.page_text import content_hash as snapshot_hash
from dmvma_intel.page_text import evidence_text
from dmvma_intel.review import approved_findings, content_hash

_BRACKET = re.compile(r"\[([^\[\]]*)\]")
_TAG = re.compile(r"(Q-[A-Z]+(?:-[A-Z]+)*)(?: (#\d+(?:, ?#\d+)*))?")
_TAG_LIKE = re.compile(r"\bQ-\w", re.IGNORECASE)
# $1,000 | CA$ 20 | US$5 | €10 | 100 CAD | 5 million dollars
_AMOUNT = r"\d[\d,]*(?:\.\d+)?(?:\s?(?:k|m|bn|thousand|million|billion)\b)?\+?"
MONEY = re.compile(
    rf"(?:\b(?:CA|US|C|A)?[$€£]\s?{_AMOUNT})"
    rf"|(?:\b{_AMOUNT}\s?(?:USD|CAD|EUR|GBP|dollars?|euros?|pounds?)\b)"
    rf"|(?:[$€£]\s?{_AMOUNT})", re.IGNORECASE)
MASK = "[amount withheld: currency not stated]"


class QualificationError(ValueError):
    """The reviewer's note cannot be enforced safely."""


@dataclass(frozen=True)
class Qualifications:
    tags: tuple[str, ...] = ()
    refs: tuple[int, ...] = ()  # Q-COUNT-ONCE: ids of the same fact


def parse_qualifications(note: str | None, rules: dict[str, TagRule]) -> Qualifications:
    """Strict parser. Raises instead of guessing: a caveat must never be silently ignored."""
    text = (note or "").strip()
    if not text:
        return Qualifications()
    tags: list[str] = []
    refs: list[int] = []
    for inner in _BRACKET.findall(text):
        match = _TAG.fullmatch(inner.strip())
        if match is None:
            if _TAG_LIKE.search(inner):
                raise QualificationError(f"malformed tag [{inner}]")
            continue
        tag, ref_text = match.groups()
        rule = rules.get(tag)
        if rule is None:
            raise QualificationError(f"unknown tag {tag}")
        if ref_text and not rule.takes_refs:
            raise QualificationError(f"{tag} does not take finding references")
        if tag not in tags:
            tags.append(tag)
        refs += [int(n) for n in re.findall(r"\d+", ref_text or "")]
    if _TAG_LIKE.search(_BRACKET.sub(" ", text)):
        raise QualificationError("tag written outside square brackets")
    if not tags:
        raise QualificationError("free-text note without a qualification tag")
    return Qualifications(tuple(sorted(tags)), tuple(sorted(set(refs))))


def mask_money(text: str) -> str:
    return MONEY.sub(MASK, text)


@dataclass
class EvidenceItem:
    """One eligible finding with its enforced qualifications."""

    finding: Finding
    org_name: str
    review_id: int
    content_hash: str
    tags: tuple[str, ...]
    delivery: str           # implemented | historical | under_development | planned | unknown
    weight: float
    specific_scope: bool
    self_reported: bool
    statement: str          # approved claim, amounts masked when required
    metrics: tuple[dict[str, Any], ...]
    dropped_metrics: tuple[str, ...]
    caveats: tuple[str, ...]
    practices: tuple[str, ...]
    page_id: int
    refs: tuple[int, ...] = ()
    unit: int = 0           # independent-evidence unit: same number = same fact

    @property
    def id(self) -> int:
        return self.finding.id

    @property
    def area(self) -> str:
        return self.finding.capability_area

    @property
    def org_id(self) -> int:
        return self.finding.org_id


@dataclass
class EvidenceSet:
    items: list[EvidenceItem] = field(default_factory=list)
    excluded: dict[int, str] = field(default_factory=dict)  # finding id -> reason

    def by_id(self) -> dict[int, EvidenceItem]:
        return {i.id: i for i in self.items}

    def where(self, *, org_id: int | None = None, area: str | None = None) -> list[EvidenceItem]:
        return [i for i in self.items if (org_id is None or i.org_id == org_id)
                and (area is None or i.area == area)]


def unit_weight(items: Iterable[EvidenceItem]) -> dict[int, float]:
    """Weight per independent unit (its best item), so duplicates never add up."""
    out: dict[int, float] = {}
    for item in items:
        out[item.unit] = max(out.get(item.unit, 0.0), item.weight)
    return out


def practices_for(claim: str, area: str, cfg: BenchmarkConfig) -> tuple[str, ...]:
    """Practice keys whose vocabulary appears in the approved claim (not the excerpt, which
    can mention things the reviewer did not approve)."""
    return tuple(p.key for p in cfg.practices if p.area == area
                 and any(re.search(pattern, claim, re.IGNORECASE) for pattern in p.patterns))


def _integrity_problem(f: Finding, evidence: FindingEvidence | None,
                       snapshot: ContentSnapshot, review: FindingReview | None) -> str | None:
    if review is None or review.decision != "approved":
        return "no approval on record"
    if review.content_hash != content_hash(f):
        return "changed since approval"
    if snapshot_hash(snapshot.markdown) != snapshot.content_hash:
        return "stored page text does not match its hash"
    if evidence is None or not evidence.stage_a_passed:
        return "no verified evidence row"
    text = evidence_text(snapshot.markdown)
    span = text[evidence.char_start or 0:evidence.char_end or 0]
    if not span or (evidence.source_span is not None and span != evidence.source_span):
        return "excerpt not at its stored position"
    return None


def _usable_metrics(f: Finding, mode: set[str | None]) -> tuple[tuple[dict[str, Any], ...],
                                                               tuple[str, ...]]:
    """Keep a figure only if the approved claim itself states it."""
    kept, dropped = [], []
    for metric in f.metrics or []:
        value = str(metric.get("value", ""))
        if "none" in mode or not value or value.lower() not in f.claim.lower():
            dropped.append(value)
        else:
            kept.append(dict(metric) | {"self_reported": "self_reported" in mode})
    return tuple(kept), tuple(dropped)


def _assign_units(items: list[EvidenceItem], links: list[tuple[int, int]]) -> None:
    """Union-find over: equivalent / possible-duplicate links, dup_group, Q-COUNT-ONCE
    references, and identical excerpts of the same organization (one sentence cited for two
    areas is still one fact). Ineligible findings can still connect two eligible ones."""
    parent: dict[Any, Any] = {}

    def find(x: Any) -> Any:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: Any, b: Any) -> None:
        parent[find(a)] = find(b)

    for a, b in links:
        union(a, b)
    for item in items:
        for ref in item.refs:
            union(item.id, ref)
        if item.finding.dup_group is not None:
            union(item.id, item.finding.dup_group)
        excerpt = " ".join(item.finding.excerpt.lower().split())
        union(item.id, (item.org_id, excerpt))
    lowest: dict[Any, int] = {}
    for item in items:
        root = find(item.id)
        lowest[root] = min(lowest.get(root, item.id), item.id)
    for item in items:
        item.unit = lowest[find(item.id)]


def collect_evidence(session: Session, cfg: BenchmarkConfig) -> EvidenceSet:
    """Every usable finding with its rules applied, plus the reason for each exclusion."""
    result = EvidenceSet()
    findings = approved_findings(session)
    ids = [f.id for f in findings]
    # Only the columns needed: the web API role may not read raw inventory columns.
    orgs = {o.id: o for o in session.scalars(select(Organization).options(load_only(
        Organization.canonical_name, Organization.is_reference,
        Organization.operating_status)).where(
        Organization.id.in_({f.org_id for f in findings})))}
    snapshots = {s.id: s for s in session.scalars(select(ContentSnapshot).where(
        ContentSnapshot.id.in_({f.snapshot_id for f in findings})))}
    primary = {f.id: (f.snapshot_id, f.excerpt) for f in findings}
    evidence: dict[int, FindingEvidence] = {}
    for row in session.scalars(select(FindingEvidence).where(
            FindingEvidence.finding_id.in_(ids)).order_by(FindingEvidence.id)):
        if (row.snapshot_id, row.excerpt) == primary[row.finding_id]:
            evidence.setdefault(row.finding_id, row)
    reviews: dict[int, FindingReview] = {}
    for review in session.scalars(select(FindingReview).where(
            FindingReview.finding_id.in_(ids)).order_by(FindingReview.id)):
        reviews[review.finding_id] = review  # the latest decision wins
    links = session.execute(select(FindingLink.finding_id, FindingLink.other_id,
                                   FindingLink.kind)).all()
    conflicted = {i for a, b, kind in links if kind == "metric_conflict" for i in (a, b)}

    for f in findings:
        org, rules = orgs[f.org_id], cfg.eligibility
        flags = set(f.flags or [])
        problem = _integrity_problem(f, evidence.get(f.id), snapshots[f.snapshot_id],
                                     reviews.get(f.id))
        if problem is None and (org.is_reference or org.operating_status == "historical"):
            problem = "organization is not an active peer"
        if problem is None and f.auto_status not in rules.allowed_auto_statuses:
            problem = f"automated check: {f.auto_status}"
        if problem is None and (f.id in conflicted or flags & set(rules.excluded_flags)):
            problem = ("unresolved conflicting figures" if f.id in conflicted
                       or "metric_conflict" in flags else "disputed evidence")
        if problem is None:
            try:
                quals = parse_qualifications(f.review_note, cfg.tags)
            except QualificationError as exc:
                problem = f"review note cannot be enforced: {exc}"
        if problem is not None:
            result.excluded[f.id] = problem
            continue
        tag_rules = [cfg.tags[t] for t in quals.tags]
        deliveries = {r.delivery for r in tag_rules}
        delivery = ("unknown" if "unknown" in deliveries or f.impl_status == "unverified"
                    or flags & set(rules.unknown_delivery_flags) else
                    "historical" if "historical" in deliveries else f.impl_status)
        weight = min([r.weight for r in tag_rules]
                     + ([rules.partial_weight] if f.auto_status == "partial" else [])
                     + ([0.5] if delivery != "implemented" else []) + [1.0])
        masked = any(r.money == "mask" for r in tag_rules)
        modes = {r.metrics for r in tag_rules}
        metrics, dropped = _usable_metrics(f, modes)
        if masked:
            metrics = tuple(m for m in metrics if not MONEY.search(str(m["value"])))
        result.items.append(EvidenceItem(
            finding=f, org_name=org.canonical_name, review_id=reviews[f.id].id,
            content_hash=content_hash(f), tags=quals.tags, refs=quals.refs, delivery=delivery,
            weight=weight, specific_scope=any(r.scope == "specific" for r in tag_rules),
            self_reported="self_reported" in modes,
            statement=mask_money(f.claim) if masked else f.claim,
            metrics=metrics, dropped_metrics=dropped,
            caveats=tuple(dict.fromkeys(r.caveat for r in tag_rules)),
            practices=practices_for(f.claim, f.capability_area, cfg),
            page_id=snapshots[f.snapshot_id].page_id))
    _assign_units(result.items, [(a, b) for a, b, kind in links if kind != "metric_conflict"])
    return result
