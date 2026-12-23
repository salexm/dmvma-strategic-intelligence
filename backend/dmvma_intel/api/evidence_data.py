"""Findings: the published view for everyone and the review workflow for reviewers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select

from dmvma_intel.api import schemas as out
from dmvma_intel.api.deps import Context
from dmvma_intel.api.errors import ApiError, not_found
from dmvma_intel.evidence import (
    EvidenceItem,
    QualificationError,
    collect_evidence,
    mask_money,
    parse_qualifications,
)
from dmvma_intel.models import (
    ContentSnapshot,
    Finding,
    FindingAssessment,
    FindingEvidence,
    FindingLink,
    FindingReview,
    Organization,
    Recommendation,
    RecommendationFinding,
)
from dmvma_intel.page_text import evidence_text
from dmvma_intel.recommendations import current_recommendations, links_for, stale_reasons
from dmvma_intel.report import safe_url
from dmvma_intel.review import (
    DECISIONS,
    approval_blocker,
    content_hash,
    priority,
    record_decision,
)

CONTEXT_CHARS = 300


def published_findings(ctx: Context, items: Sequence[EvidenceItem]) -> list[out.PublishedFinding]:
    seen = dict(ctx.session.execute(
        select(ContentSnapshot.id, ContentSnapshot.last_seen_at)
        .where(ContentSnapshot.id.in_({i.finding.snapshot_id for i in items}))).all())
    result = []
    for i in items:
        # The excerpt repeats the claim's figures, so it follows the same masking rule.
        masked = any(ctx.config.tags[t].money == "mask" for t in i.tags)
        result.append(out.PublishedFinding(
            id=i.id, org_id=i.org_id, org_name=i.org_name, area=i.area, statement=i.statement,
            excerpt=mask_money(i.finding.excerpt) if masked else i.finding.excerpt,
            delivery=i.delivery, caveats=list(i.caveats), metrics=[_metric(m) for m in i.metrics],
            source_url=safe_url(i.finding.source_url), seen_on=seen.get(i.finding.snapshot_id),
            ai_status=i.finding.auto_status))
    return result


def _metric(m: dict[str, Any]) -> out.Metric:
    return out.Metric(value=str(m.get("value", "")),
                      description=str(m["description"]) if m.get("description") else None,
                      self_reported=m.get("self_reported"))


def published_page(ctx: Context, *, org_id: int | None, area: str | None, page: int,
                   page_size: int) -> out.Page[out.PublishedFinding]:
    items = ctx.evidence.where(org_id=org_id, area=area)
    start = (page - 1) * page_size
    return out.Page[out.PublishedFinding](
        items=published_findings(ctx, items[start:start + page_size]), total=len(items),
        page=page, page_size=page_size)


def published_one(ctx: Context, finding_id: int) -> out.PublishedFinding:
    item = ctx.evidence.by_id().get(finding_id)
    if item is None:
        raise not_found("Finding")
    return published_findings(ctx, [item])[0]


# --- Review queue -----------------------------------------------------------------------------


def _queue_fields(f: Finding, org_name: str) -> dict[str, Any]:
    level, reasons = priority(f)
    return dict(
        id=f.id, org_id=f.org_id, org_name=org_name, area=f.capability_area, claim=f.claim,
        review_status=f.review_status, ai_status=f.auto_status, evidence_state=f.evidence_state,
        review_priority=level, priority_reasons=reasons, flags=list(f.flags or []),
        duplicate_kind=f.dup_kind, reviewed_by=f.reviewed_by, reviewed_at=f.reviewed_at)


def queue(ctx: Context, *, q: str | None, org_id: int | None, areas: Sequence[str],
          review: Sequence[str], ai: Sequence[str], priorities: Sequence[str],
          flagged: bool | None, page: int, page_size: int) -> out.Page[out.ReviewQueueItem]:
    query = (select(Finding, Organization.canonical_name)
             .join(Organization, Organization.id == Finding.org_id))
    if q:
        query = query.where(or_(Finding.claim.icontains(q, autoescape=True),
                                Finding.excerpt.icontains(q, autoescape=True),
                                Organization.canonical_name.icontains(q, autoescape=True)))
    if org_id is not None:
        query = query.where(Finding.org_id == org_id)
    for column, values in ((Finding.capability_area, areas), (Finding.review_status, review),
                           (Finding.auto_status, ai)):
        if values:
            query = query.where(column.in_(values))
    # Review priority is a Python rule shared with the CSV export, so ordering happens here.
    # A few hundred findings: far below the size where this would need its own column.
    items = [out.ReviewQueueItem(**_queue_fields(f, name))
             for f, name in ctx.session.execute(query)]
    items = [i for i in items if (not priorities or i.review_priority in priorities)
             and (flagged is None or bool(i.flags) == flagged)]
    items.sort(key=lambda i: (i.review_status != "pending", i.review_priority, i.org_name,
                              i.area, i.id))
    start = (page - 1) * page_size
    return out.Page[out.ReviewQueueItem](items=items[start:start + page_size], total=len(items),
                                         page=page, page_size=page_size)


def _event(r: Any) -> out.ReviewEvent:
    return out.ReviewEvent(
        decision=r.decision, previous_status=r.previous_status, reviewer=r.reviewer,
        reviewer_user_id=r.reviewer_user_id, note=r.note,
        via="web" if r.source_file == "web" else "csv", at=r.reviewed_at)


def history(ctx: Context, model: Any, column: Any, item_id: int) -> list[out.ReviewEvent]:
    return [_event(r) for r in ctx.session.scalars(
        select(model).where(column == item_id).order_by(model.id.desc()))]


def _excerpts(ctx: Context, finding_id: int) -> list[out.EvidenceExcerpt]:
    rows = ctx.session.execute(
        select(FindingEvidence, ContentSnapshot)
        .join(ContentSnapshot, ContentSnapshot.id == FindingEvidence.snapshot_id)
        .where(FindingEvidence.finding_id == finding_id).order_by(FindingEvidence.id))
    result = []
    for e, snapshot in rows:
        before = after = ""
        if e.char_start is not None and e.char_end is not None:
            text = evidence_text(snapshot.markdown)
            before = text[max(0, e.char_start - CONTEXT_CHARS):e.char_start]
            after = text[e.char_end:e.char_end + CONTEXT_CHARS]
        result.append(out.EvidenceExcerpt(
            id=e.id, excerpt=e.excerpt, context_before=before, context_after=after,
            match_method=e.match_method, passed_text_check=e.stage_a_passed,
            source_url=safe_url(e.source_url), page_title=snapshot.title,
            seen_on=snapshot.last_seen_at))
    return result


def review_one(ctx: Context, finding_id: int) -> out.ReviewFinding:
    row = ctx.session.execute(
        select(Finding, Organization.canonical_name)
        .join(Organization, Organization.id == Finding.org_id)
        .where(Finding.id == finding_id)).one_or_none()
    if row is None:
        raise not_found("Finding")
    f, org_name = row
    links = ctx.session.scalars(select(FindingLink).where(
        or_(FindingLink.finding_id == f.id, FindingLink.other_id == f.id))
        .order_by(FindingLink.id))
    cited = ctx.session.execute(
        select(Recommendation.id, Recommendation.title, Recommendation.review_status)
        .join(RecommendationFinding, RecommendationFinding.recommendation_id == Recommendation.id)
        .where(RecommendationFinding.finding_id == f.id, Recommendation.is_current)
        .order_by(Recommendation.id))
    assessments = ctx.session.scalars(select(FindingAssessment).where(
        FindingAssessment.finding_id == f.id).order_by(FindingAssessment.id))
    return out.ReviewFinding(
        **_queue_fields(f, org_name), content_hash=content_hash(f), category=f.category,
        delivery_status=f.impl_status, excerpt=f.excerpt, uncertainty=f.uncertainty,
        inferred=f.is_inferred, metrics=[_metric(m) for m in f.metrics or []],
        dates=[str(d) for d in f.date_mentions or []], source_url=safe_url(f.source_url),
        evidence=_excerpts(ctx, f.id),
        assessments=[out.AiAssessment(
            evidence_id=a.evidence_id, model=a.model, verdict=a.verdict, overstates=a.overstates,
            status_mismatch=a.status_mismatch, area_fits=a.area_fits, rationale=a.rationale)
            for a in assessments],
        related=[out.RelatedFinding(
            finding_id=link.other_id if link.finding_id == f.id else link.finding_id,
            kind=link.kind, explanations=[str(x) for x in link.detail.get("explanations", [])])
            for link in links],
        review_note=f.review_note, approval_blocker=approval_blocker(f),
        used_in_benchmark=f.id in ctx.evidence.by_id(),
        excluded_reason=ctx.evidence.excluded.get(f.id),
        cited_by=[out.CitedBy(recommendation_id=i, title=t, review_status=s) for i, t, s in cited],
        history=history(ctx, FindingReview, FindingReview.finding_id, f.id))


# --- Decisions --------------------------------------------------------------------------------


def check_decision(ctx: Context, body: out.FindingDecision | out.RecommendationDecision,
                   current_hash: str, current_status: str) -> None:
    """Rules shared by finding and recommendation reviews."""
    if ctx.demo and body.comment:
        raise ApiError(422, "comments_disabled", "Comments are turned off in the public demo")
    if body.content_hash != current_hash:
        raise ApiError(409, "content_changed",
                       "This item changed after you opened it. Read it again before deciding.")
    if body.expected_status != current_status:
        raise ApiError(409, "already_decided",
                       "Someone else decided on this item first. Check the history.")


def _note(ctx: Context, finding: Finding, body: out.FindingDecision) -> str | None:
    """The stored note. It is parsed back with the evidence gate's own strict parser, so an
    approval made here can never be silently ignored (or its limits lost) later."""
    comment = " ".join(body.comment.split()) if body.comment else None
    if comment and (set("[]|") & set(comment) or "Q-" in comment.upper()):
        raise ApiError(422, "invalid_comment",
                       "Comments may not contain brackets, '|' or 'Q-' codes")
    if body.decision == "reject":
        if body.reason is None:
            raise ApiError(422, "reason_required", "Choose a reason for rejecting")
        if body.qualifications:
            raise ApiError(422, "invalid_request", "Qualifications only apply to approvals")
        return body.reason.replace("_", " ").capitalize() + (f": {comment}" if comment else "")
    if body.reason is not None:
        raise ApiError(422, "invalid_request", "A reason only applies to rejections")
    if comment and not body.qualifications:
        raise ApiError(422, "qualification_required",
                       "To approve with a comment, also choose the qualification it explains")
    parts = []
    for item in body.qualifications:
        rule = ctx.config.tags.get(item.tag)
        if rule is None:
            raise ApiError(422, "unknown_qualification", "Unknown qualification")
        if rule.takes_refs != bool(item.refs):
            raise ApiError(422, "invalid_references",
                           f"{item.tag} needs finding references" if rule.takes_refs
                           else f"{item.tag} does not take finding references")
        refs = sorted(set(item.refs))
        if refs:
            known = set(ctx.session.scalars(select(Finding.id).where(
                Finding.id.in_(refs), Finding.org_id == finding.org_id,
                Finding.id != finding.id)))
            if known != set(refs):
                raise ApiError(422, "invalid_references",
                               "References must be other findings of the same organization")
        suffix = " " + ",".join(f"#{r}" for r in refs) if refs else ""
        parts.append(f"[{item.tag}{suffix}] {rule.caveat}")
    if comment:
        parts.append(comment)
    note = " | ".join(parts) or None
    try:
        parse_qualifications(note, ctx.config.tags)
    except QualificationError as exc:
        raise ApiError(422, "invalid_note", "The review note cannot be enforced") from exc
    return note


def affected_recommendations(ctx: Context) -> list[out.AffectedRecommendation]:
    """Current recommendations whose evidence no longer holds after this decision."""
    evidence = collect_evidence(ctx.session, ctx.config)
    recs = current_recommendations(ctx.session)
    links = links_for(ctx.session, [r.id for r in recs])
    return [out.AffectedRecommendation(recommendation_id=r.id, title=r.title,
                                       review_status=r.review_status, stale_reasons=reasons)
            for r in recs if (reasons := stale_reasons(links[r.id], evidence))]


def decide(ctx: Context, finding_id: int, body: out.FindingDecision) -> out.FindingDecisionResult:
    # Row lock: two reviewers deciding at once are handled one after the other.
    finding = ctx.session.scalar(select(Finding).where(Finding.id == finding_id)
                                 .with_for_update())
    if finding is None:
        raise not_found("Finding")
    check_decision(ctx, body, content_hash(finding), finding.review_status)
    decision = DECISIONS[body.decision]
    if decision == "approved" and (blocker := approval_blocker(finding)):
        raise ApiError(409, "cannot_approve", f"This finding {blocker}")
    applied = record_decision(ctx.session, finding, decision, ctx.user.email,
                              _note(ctx, finding, body), datetime.now(UTC), source="web",
                              reviewer_user_id=ctx.user.user_id)
    ctx.session.flush()
    ctx.__dict__.pop("evidence", None)  # recompute with the decision included
    result = out.FindingDecisionResult(applied=applied, finding=review_one(ctx, finding_id),
                                       affected_recommendations=affected_recommendations(ctx))
    ctx.commit()
    return result
