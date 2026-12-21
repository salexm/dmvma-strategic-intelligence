"""Phase 4: near-duplicate grouping and conflicting-metric detection (deterministic, offline).

Nothing is merged, rewritten or deleted. This module only derives *relations* between
findings of the same organization (``finding_links``) and a review group (``dup_group``):

- **equivalent**: same capability area, same delivery status, same numbers, and the same
  content once superficial reporting phrases are ignored ("X says that…", "X reports…",
  "X lists…"). The original wording, including self-reported attribution, is kept.
  Equivalent findings may reuse an assessment when their evidence is the identical excerpt.
- **possible_duplicate** (ambiguous): same area, overlapping evidence or partly similar
  wording, but not clearly the same claim. Flagged for a human; never treated as one.
- Claims that merely share an excerpt but say different things are left distinct.

**metric_conflict**: two findings of one organization report values for what looks like the
same quantity (similar description and unit) that differ. Both stay, each with its exact
source, dates and attribution; the link records whether different reporting periods or
populations could explain the difference. Neither figure is chosen.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from dmvma_intel.extraction import _norm, _numbers
from dmvma_intel.models import Finding, FindingEvidence, FindingLink, Organization

_REPORTING = re.compile(
    r"\b(?:says|said|states|stated|reports|reported|notes|noted|lists|listed|describes|"
    r"described|indicates|indicated|claims|claimed|announces|announced|explains|explained|"
    r"highlights|highlighted|mentions|mentioned|according to)\b(?:\s+that)?")
_STOP = frozenset("a an the its it that which and of for to in on with by as is are was were "
                  "be been being has have had this these their our its' at from".split())
_WORD = re.compile(r"[a-z0-9$%][a-z0-9$%.,+'-]*")


def _stem(word: str) -> str:
    word = word.strip(".,'-")
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") \
        else word


def org_tokens(name: str) -> set[str]:
    """Words of the organization's own name/acronym: subject noise when comparing claims."""
    raw = _norm(name)
    words = set(re.findall(r"[a-z0-9]+", raw))
    words |= {w.lower() for w in re.findall(r"\(([^)]+)\)", name)}
    acronym = "".join(w[0] for w in re.findall(r"[a-z0-9]+", re.sub(r"\(.*?\)", "", raw)))
    if len(acronym) >= 2:
        words.add(acronym)
    return words


def claim_core(claim: str, org_words: set[str]) -> list[str]:
    """Comparison form only: no reporting phrase, no org name, no stopwords, light stem."""
    text = _REPORTING.sub(" ", _norm(claim))
    words = [_stem(w) for w in _WORD.findall(text)]
    return [w for w in words if w and w not in _STOP and w not in org_words]


def jaccard(a: Sequence[str], b: Sequence[str]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa | sb else 1.0


@dataclass(frozen=True)
class _F:
    id: int
    area: str
    status: str
    core: tuple[str, ...]
    numbers: frozenset[str]
    evidence: frozenset[tuple[int, str]]  # (snapshot_id, excerpt_hash)
    spans: tuple[tuple[int, int, int], ...]  # (snapshot_id, start, end)


def _overlap(a: _F, b: _F) -> bool:
    if a.evidence & b.evidence:
        return True
    return any(sa == sb and s1 < e2 and s2 < e1
               for sa, s1, e1 in a.spans for sb, s2, e2 in b.spans)


EQUIVALENT_MIN = 0.8
AMBIGUOUS_MIN = 0.35


def classify_pair(a: _F, b: _F) -> str | None:
    if a.area != b.area:
        return None  # one excerpt can support distinct facts in different areas
    sim = jaccard(a.core, b.core)
    same_facts = a.status == b.status and a.numbers == b.numbers
    # Equivalent = identical normalised content, or very similar AND backed by the same
    # evidence. Similar wording from different pages (e.g. a chapter-specific variant) is
    # only a possible duplicate: a human decides.
    if same_facts and (a.core == b.core or (sim >= EQUIVALENT_MIN and _overlap(a, b))):
        return "equivalent"
    if (_overlap(a, b) and sim >= AMBIGUOUS_MIN) or sim >= 0.6:
        return "possible_duplicate"
    return None


# --- metrics --------------------------------------------------------------------------------

_MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9}
_PERIOD = re.compile(r"\b(?:(?:in|since|during|for|by)\s+)?(?:19|20)\d{2}\b|\blast\s+\d+\s+"
                     r"(?:years?|months?)\b|\b(?:annually|each year|every year|per year|"
                     r"a year|this year|last year|to date|since (?:its )?(?:inception|"
                     r"founding))\b", re.I)
_DESC_STOP = _STOP | {"total", "number", "amount", "reported", "approximately", "over",
                      "more", "than", "nearly", "about"}
# Only aggregate / outcome figures are compared. Prices, fee tiers, discounts, eligibility
# thresholds and durations describe different things by design and are never "conflicts".
_AGGREGATE = {"served", "serving", "serve", "impacted", "impact", "helped", "help", "reached",
              "saved", "saving", "savings", "distributed", "awarded", "raised", "supported",
              "secured", "provided", "assisted", "funded", "paid", "granted", "created"}
_GENERIC = {"music", "industry", "community", "total", "cumulative"}
_DURATION = re.compile(r"\b(?:years?|months?|weeks?|days?|hours?)\b", re.I)


def metric_value(value: str) -> tuple[float, str] | None:
    """('$1.5 million' -> (1500000.0, '$')); unit '$', '%' or '' (count)."""
    text = value.lower().replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(k|m|b|thousand|million|billion)?\b", text)
    if not match:
        return None
    number = float(match.group(1)) * _MULT.get(match.group(2) or "", 1.0)
    unit = "$" if "$" in text or "usd" in text or "dollar" in text else \
        "%" if "%" in text or "percent" in text else \
        "duration" if _DURATION.search(text) else ""
    return number, unit


def _desc_words(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z]+", text.lower())} - _DESC_STOP


def periods(text: str) -> list[str]:
    return sorted({" ".join(m.group(0).lower().split()) for m in _PERIOD.finditer(text)})


@dataclass(frozen=True)
class _M:
    finding_id: int
    value: str
    number: float
    unit: str
    words: frozenset[str]
    periods: tuple[str, ...]
    claim: str
    source_url: str | None
    outcome: bool = True  # finding_type outcome_metric or an aggregate verb in the description

    @property
    def verbs(self) -> frozenset[str]:
        return self.words & _AGGREGATE

    @property
    def objects(self) -> frozenset[str]:
        """What is being counted ("professionals", "healthcare costs")."""
        return self.words - _AGGREGATE - _GENERIC


def metric_conflict(a: _M, b: _M) -> dict[str, Any] | None:
    if (a.finding_id == b.finding_id or a.unit != b.unit or a.unit == "duration"
            or a.number == b.number):
        return None
    if not (a.outcome or a.verbs) or not (b.outcome or b.verbs):
        return None  # prices, fees, discounts, thresholds: different things by design
    if not a.objects or not b.objects:
        return None
    overlap = len(a.objects & b.objects) / min(len(a.objects), len(b.objects))
    if overlap < 0.5:
        return None
    reasons = []
    if a.periods != b.periods:
        reasons.append("different reporting periods possible")
    if a.objects != b.objects:
        reasons.append("different populations possible")
    if a.verbs != b.verbs:
        reasons.append("different measurement definitions possible ("
                       + " vs ".join(", ".join(sorted(v)) or "unspecified"
                                     for v in (a.verbs, b.verbs)) + ")")
    return {
        "a": {"finding_id": a.finding_id, "value": a.value, "periods": list(a.periods),
              "claim": a.claim, "source_url": a.source_url},
        "b": {"finding_id": b.finding_id, "value": b.value, "periods": list(b.periods),
              "claim": b.claim, "source_url": b.source_url},
        "explanations": reasons or ["no period or definition difference detected: "
                                    "unexplained difference"],
        "resolution": "none — both figures kept with their sources for human review",
    }


# --- driver -----------------------------------------------------------------------------------


def consolidate(session: Session) -> dict[str, int]:
    """Recompute all derived links and duplicate groups (idempotent)."""
    session.execute(delete(FindingLink))
    findings = list(session.scalars(select(Finding).order_by(Finding.id)))
    names = dict(session.execute(select(Organization.id, Organization.canonical_name)).all())
    evidence: dict[int, list[FindingEvidence]] = defaultdict(list)
    for ev in session.scalars(select(FindingEvidence)):
        evidence[ev.finding_id].append(ev)

    by_org: dict[int, list[Finding]] = defaultdict(list)
    for f in findings:
        by_org[f.org_id].append(f)
        f.dup_group, f.dup_kind = None, None
    counts = {"equivalent": 0, "possible_duplicate": 0, "metric_conflict": 0,
              "equivalent_groups": 0, "ambiguous_groups": 0}
    parent: dict[int, int] = {f.id: f.id for f in findings}
    kinds: dict[int, set[str]] = defaultdict(set)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for org_id, group in by_org.items():
        words = org_tokens(names.get(org_id, ""))
        items = [_F(f.id, f.capability_area, f.impl_status, tuple(claim_core(f.claim, words)),
                    frozenset(_numbers(f.claim)),
                    frozenset((e.snapshot_id, e.excerpt_hash) for e in evidence[f.id]),
                    tuple((e.snapshot_id, e.char_start, e.char_end) for e in evidence[f.id]
                          if e.char_start is not None)) for f in group]
        for a, b in combinations(items, 2):
            kind = classify_pair(a, b)
            if kind is None:
                continue
            session.add(FindingLink(finding_id=a.id, other_id=b.id, kind=kind,
                                    detail={"similarity": round(jaccard(a.core, b.core), 3),
                                            "shared_evidence": bool(a.evidence & b.evidence)}))
            counts[kind] += 1
            ra, rb = find(a.id), find(b.id)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
            kinds[min(ra, rb)].add(kind)
            kinds[min(ra, rb)] |= kinds.pop(max(ra, rb), set())

        metrics = []
        for f in group:
            for m in f.metrics or []:
                parsed = metric_value(str(m.get("value", "")))
                if parsed:
                    metrics.append(_M(f.id, str(m["value"]), parsed[0], parsed[1],
                                      frozenset(_desc_words(str(m.get("description", "")))),
                                      tuple(periods(f.claim + " " + f.excerpt)), f.claim,
                                      f.source_url, f.category == "outcome_metric"))
        seen: set[tuple[int, int]] = set()
        for a, b in combinations(metrics, 2):
            detail = metric_conflict(a, b)
            pair = (min(a.finding_id, b.finding_id), max(a.finding_id, b.finding_id))
            if detail is None or pair in seen:
                continue
            seen.add(pair)
            session.add(FindingLink(finding_id=pair[0], other_id=pair[1],
                                    kind="metric_conflict", detail=detail))
            counts["metric_conflict"] += 1

    members: dict[int, list[Finding]] = defaultdict(list)
    for f in findings:
        members[find(f.id)].append(f)
    for root, fs in members.items():
        if len(fs) < 2:
            continue
        group_kinds = set()
        for r, ks in kinds.items():
            if find(r) == root:
                group_kinds |= ks
        kind = "equivalent" if group_kinds == {"equivalent"} else "ambiguous"
        counts[f"{kind}_groups"] += 1
        for f in fs:
            f.dup_group, f.dup_kind = root, kind
    session.flush()
    conflicted: set[int] = set()
    for link in session.scalars(select(FindingLink).where(
            FindingLink.kind == "metric_conflict")):
        conflicted |= {link.finding_id, link.other_id}
    for f in findings:
        flags = set(f.flags or []) - {"possible_duplicate", "metric_conflict"}
        if f.dup_kind == "ambiguous":
            flags.add("possible_duplicate")
        if f.id in conflicted:
            flags.add("metric_conflict")
        if sorted(flags) != sorted(f.flags or []):
            f.flags = sorted(flags)
    session.flush()
    return counts
