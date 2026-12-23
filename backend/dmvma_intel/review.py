"""Phase 4 Stage C: human review of findings.

Two entrances share the same rules (``approval_blocker``, ``record_decision``): the web app and
a private CSV round-trip.

Export -> a reviewer fills ``decision`` (approve | reject), ``reviewer`` and ``review_note``
-> import. The import is all-or-nothing and only ever changes review fields:

- rows are matched by the stable ``finding_id``; unknown or duplicate ids are errors;
- ``content_hash`` (computed from the database at export time) must still match the finding,
  and the content columns in the CSV must be unchanged — edits to claims, excerpts or statuses
  are rejected, never applied;
- a decision needs a reviewer; approving requires Stage A to have passed and current evidence;
- every applied decision is appended to ``finding_reviews`` (history is never rewritten);
  re-importing the same decision is a no-op.

Only ``approved_findings()`` may feed Phase 5: human-approved, Stage-A-passing, current.
Spreadsheet formula injection is neutralised on export (scraped text is untrusted).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dmvma_intel.models import (
    Finding,
    FindingEvidence,
    FindingLink,
    FindingReview,
    Organization,
)

COLUMNS = ["priority", "priority_reasons", "finding_id", "content_hash", "organization",
           "capability_area", "finding_type", "claim", "delivery_status", "excerpt",
           "source_url", "match_method", "stage_a_passed", "auto_status", "judge_rationale",
           "flags", "dup_group", "dup_kind", "related_findings", "metrics", "date_mentions",
           "evidence_count", "evidence_state", "review_status", "decision", "reviewer",
           "review_note"]
# Review order: P1 = must look (failed checks, conflicts, ambiguous duplicates, judge
# concerns), P2 = should look (partial / uncertain / inferred), P3 = AI-checked supported.
P1_FLAGS = ("metric_conflict", "possible_duplicate", "judge_status_mismatch",
            "judge_overstates", "area_questioned", "excerpt_injection_suspected")
P2_FLAGS = ("inferred", "metric_not_in_excerpt", "date_not_in_excerpt",
            "status_differs_across_sources")


def priority(f: Finding) -> tuple[str, list[str]]:
    flags = set(f.flags or [])
    reasons = []
    if not f.stage_a_passed:
        reasons.append("failed Stage A")
    if f.auto_status in ("unsupported", "contradicted"):
        reasons.append(f"judge: {f.auto_status}")
    if f.evidence_state != "current":
        reasons.append("stale evidence")
    reasons += [flag for flag in P1_FLAGS if flag in flags]
    if reasons:
        return "P1", reasons
    if f.auto_status in ("partial", "needs_review"):
        reasons.append(f"judge: {f.auto_status}")
    reasons += [flag for flag in P2_FLAGS if flag in flags]
    return ("P2", reasons) if reasons else ("P3", ["AI-checked supported"])
# Columns whose values come from the database and must come back unchanged.
CONTENT_COLUMNS = ("claim", "excerpt", "delivery_status", "capability_area")
DECISIONS = {"approve": "approved", "approved": "approved", "reject": "rejected",
             "rejected": "rejected"}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def content_hash(f: Finding) -> str:
    payload = json.dumps([f.id, f.org_id, f.claim, f.excerpt, f.impl_status,
                          f.capability_area, f.snapshot_id], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def csv_safe(value: object) -> str:
    """CSV/spreadsheet formula-injection guard for untrusted text."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def csv_unsafe(value: str) -> str:
    return value[1:] if value.startswith("'") and value[1:2] in _FORMULA_PREFIXES else value


def _related(session: Session) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for link in session.scalars(select(FindingLink).order_by(FindingLink.id)):
        note = link.kind
        if link.kind == "metric_conflict":
            note += " (" + "; ".join(link.detail.get("explanations", [])) + ")"
        out.setdefault(link.finding_id, []).append(f"{note} -> #{link.other_id}")
        out.setdefault(link.other_id, []).append(f"{note} -> #{link.finding_id}")
    return out


def export_review_csv(session: Session, path: Path) -> int:
    counts = dict(session.execute(select(FindingEvidence.finding_id, func.count())
                                  .group_by(FindingEvidence.finding_id)).all())
    related = _related(session)
    rows = session.execute(select(Finding, Organization.canonical_name)
                           .join(Organization, Organization.id == Finding.org_id)).all()
    rows = sorted(rows, key=lambda r: (priority(r[0])[0], r[1], r[0].capability_area,
                                       r[0].dup_group or r[0].id, r[0].id))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(COLUMNS)
        for f, org in rows:
            level, reasons = priority(f)
            writer.writerow([csv_safe(v) for v in (
                level, "; ".join(reasons), f.id, content_hash(f), org, f.capability_area,
                f.category, f.claim, f.impl_status, f.excerpt, f.source_url, f.match_method,
                f.stage_a_passed, f.auto_status, f.judge_rationale, ";".join(f.flags or []),
                f.dup_group or "", f.dup_kind or "", " | ".join(related.get(f.id, [])),
                json.dumps(f.metrics or []), ";".join(f.date_mentions or []),
                counts.get(f.id, 0), f.evidence_state, f.review_status, "", "", "")])
    return len(rows)


@dataclass
class ImportReport:
    applied: int = 0
    unchanged: int = 0
    blank: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def approval_blocker(finding: Finding) -> str | None:
    """Why this finding may not be approved by anyone, or None."""
    if not finding.stage_a_passed:
        return "failed Stage A (excerpt not verified in the source); it cannot be approved"
    if finding.evidence_state != "current":
        return "has stale evidence; it cannot be approved"
    return None


def record_decision(session: Session, finding: Finding, decision: str, reviewer: str,
                    note: str | None, now: datetime, *, source: str,
                    reviewer_user_id: uuid.UUID | None = None) -> bool:
    """Append to history, then mirror on the finding. False = same decision already on record."""
    if (finding.review_status, finding.reviewed_by, finding.review_note) == (
            decision, reviewer, note):
        return False
    session.add(FindingReview(finding_id=finding.id, decision=decision,
                              previous_status=finding.review_status, reviewer=reviewer,
                              note=note, content_hash=content_hash(finding),
                              source_file=source[:300], reviewer_user_id=reviewer_user_id,
                              reviewed_at=now))
    finding.review_status, finding.reviewed_by = decision, reviewer
    finding.review_note, finding.reviewed_at = note, now
    return True


def import_review_csv(session: Session, path: Path, now: datetime) -> ImportReport:
    """Validate the whole file first; apply nothing if any row is invalid."""
    report = ImportReport()
    raw = path.read_bytes()
    file_ref = f"{path.name}#sha256:{hashlib.sha256(raw).hexdigest()[:16]}"
    # Stream parsing with newline="" keeps newlines INSIDE quoted fields (multi-line
    # excerpts); splitting into lines first would silently corrupt them.
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    missing = set(COLUMNS) - set(reader.fieldnames or [])
    if missing:
        report.errors.append(f"missing columns: {sorted(missing)}")
        return report
    rows = list(reader)
    ids = Counter(r["finding_id"].strip() for r in rows)
    planned: list[tuple[Finding, str, str, str | None]] = []
    for n, row in enumerate(rows, start=2):  # line numbers as a spreadsheet shows them
        fid = row["finding_id"].strip()
        decision_raw = row["decision"].strip().lower()
        if ids[fid] > 1:
            report.errors.append(f"line {n}: finding_id {fid} appears {ids[fid]} times")
            continue
        if not fid.isdigit():
            report.errors.append(f"line {n}: invalid finding_id {fid!r}")
            continue
        finding = session.get(Finding, int(fid))
        if finding is None:
            report.errors.append(f"line {n}: unknown finding_id {fid}")
            continue
        current_hash = content_hash(finding)
        if row["content_hash"].strip() != current_hash:
            report.errors.append(f"line {n}: finding {fid} changed since export "
                                 "(content_hash mismatch) — re-export and review again")
            continue
        db_values = {"claim": finding.claim, "excerpt": finding.excerpt,
                     "delivery_status": finding.impl_status,
                     "capability_area": finding.capability_area}
        edited = [c for c in CONTENT_COLUMNS if csv_unsafe(row[c]) != (db_values[c] or "")]
        if edited:
            report.errors.append(f"line {n}: finding {fid} content columns edited {edited}; "
                                 "content changes are not accepted through review")
            continue
        if not decision_raw:
            report.blank += 1
            continue
        if decision_raw not in DECISIONS:
            report.errors.append(f"line {n}: invalid decision {decision_raw!r} "
                                 "(use approve or reject)")
            continue
        decision = DECISIONS[decision_raw]
        reviewer = row["reviewer"].strip()
        if not reviewer:
            report.errors.append(f"line {n}: a decision requires a reviewer")
            continue
        if decision == "approved" and (blocker := approval_blocker(finding)):
            report.errors.append(f"line {n}: finding {fid} {blocker}")
            continue
        note = row["review_note"].strip() or None
        planned.append((finding, decision, reviewer[:120], note))
    if report.errors:
        return report
    for finding, decision, reviewer, note in planned:
        if record_decision(session, finding, decision, reviewer, note, now, source=file_ref):
            report.applied += 1
        else:
            report.unchanged += 1
    session.flush()
    return report


def approved_findings(session: Session) -> list[Finding]:
    """The ONLY findings Phase 5 may use."""
    return list(session.scalars(select(Finding).where(
        Finding.review_status == "approved", Finding.stage_a_passed.is_(True),
        Finding.evidence_state == "current").order_by(Finding.org_id, Finding.id)))


def review_history(session: Session, finding_id: int) -> list[dict[str, Any]]:
    return [{"decision": r.decision, "previous": r.previous_status, "reviewer": r.reviewer,
             "note": r.note, "at": r.reviewed_at, "file": r.source_file}
            for r in session.scalars(select(FindingReview).where(
                FindingReview.finding_id == finding_id).order_by(FindingReview.id))]
