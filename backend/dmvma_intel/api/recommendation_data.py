"""Recommendations: published ones for everyone, drafts and decisions for reviewers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import select

from dmvma_intel.api import schemas as out
from dmvma_intel.api.deps import Context
from dmvma_intel.api.errors import ApiError, not_found
from dmvma_intel.api.evidence_data import check_decision, history
from dmvma_intel.benchmark import AREA_LABELS
from dmvma_intel.models import Recommendation, RecommendationFinding, RecommendationReview
from dmvma_intel.recommendations import (
    current_recommendations,
    links_for,
    publishable_recommendations,
    recommendation_hash,
    record_recommendation_decision,
    shown_reason,
    stale_reasons,
)
from dmvma_intel.report import build_citations, plain_text, plan_roadmap, safe_url
from dmvma_intel.review import DECISIONS

DECISION_NOTICE = ("Approval means a reviewer accepts this as advice. It is not a decision to "
                   "carry it out: that belongs to leadership and is not recorded here.")

CRITERIA = {"alignment": "Fit with documented needs", "evidence": "Strength of evidence",
            "feasibility": "Feasibility", "resources": "Lightness of effort"}


@dataclass
class View:
    """A recommendation with its evidence state re-checked now, not read from a stored flag."""

    rec: Recommendation
    links: list[RecommendationFinding]
    stale: list[str]
    published: bool
    orgs: list[str] = field(default_factory=list)

    def summary(self) -> out.RecommendationSummary:
        return out.RecommendationSummary(**self.fields())

    def fields(self) -> dict:
        r = self.rec
        return dict(
            id=r.id, key=r.key, version=r.version, title=r.title, summary=r.summary,
            area=r.category, area_label=AREA_LABELS[r.category], action=r.action,
            priority=r.priority, confidence=r.confidence, evidence_strength=r.evidence_strength,
            effort=r.effort, review_status=r.review_status,
            evidence_state="stale" if self.stale else "current", published=self.published,
            organizations=self.orgs, finding_ids=[link.finding_id for link in self.links])


def recommendation_views(ctx: Context) -> list[View]:
    """Current versions the caller may see: viewers get published ones only."""
    published = {r.id for r in publishable_recommendations(ctx.session, ctx.evidence)}
    recs = [r for r in current_recommendations(ctx.session)
            if ctx.user.can("reviewer") or r.id in published]
    links = links_for(ctx.session, [r.id for r in recs])
    names = {i.id: i.org_name for i in ctx.evidence.items}
    return [View(r, links[r.id], stale_reasons(links[r.id], ctx.evidence), r.id in published,
                 list(dict.fromkeys(names[link.finding_id] for link in links[r.id]
                                    if link.finding_id in names))) for r in recs]


def listing(ctx: Context, *, published: bool | None, priorities: list[str],
            confidences: list[str], areas: list[str], review: list[str],
            evidence_state: str | None) -> list[out.RecommendationSummary]:
    items = [v.summary() for v in recommendation_views(ctx)]
    return [i for i in items
            if (published is None or i.published == published)
            and (not priorities or i.priority in priorities)
            and (not confidences or i.confidence in confidences)
            and (not areas or i.area in areas) and (not review or i.review_status in review)
            and (evidence_state is None or i.evidence_state == evidence_state)]


def detail(ctx: Context, rec_id: int) -> out.RecommendationDetail:
    view = next((v for v in recommendation_views(ctx) if v.rec.id == rec_id), None)
    if view is None:
        raise not_found("Recommendation")
    r, reviewer = view.rec, ctx.user.can("reviewer")
    org_ids = {i.id: i.org_id for i in ctx.evidence.items}
    explain = r.priority_detail
    return out.RecommendationDetail(
        **view.fields(), relevance=r.relevance_to_dmvma, overlap=r.dmvma_overlap_note,
        needs=[out.Need(text=plain_text(n["text"]), kind=n["kind"], status=n["status"])
               for n in r.dmvma_needs],
        possible_benefits=r.benefit_hypotheses, steps=[out.Step(**s) for s in r.steps],
        timeline=r.timeline, resources=r.resources, risks=r.risks, dependencies=r.dependencies,
        kpis=r.kpis, limitations=r.evidence_limitations, confidence_reason=r.confidence_reason,
        priority_explanation=out.PriorityExplanation(
            score=explain["score"], held_down_by=explain["caps"], stable=explain["stable"],
            other_levels=explain["other_bands"], note=explain["note"],
            ratings=[out.Rating(criterion=k, label=label, **explain["ratings"][k] | {
                "reason": shown_reason(explain["ratings"][k]["reason"])})
                     for k, label in CRITERIA.items()]),
        citations=[out.Citation(
            finding_id=c.finding_id, org_id=org_ids[c.finding_id], org_name=c.org_name,
            statement=c.statement, caveats=c.caveats, source_url=safe_url(c.url),
            seen_on=c.seen_on) for c in build_citations(
                ctx.session, ctx.evidence, {link.finding_id for link in view.links})],
        decision_notice=DECISION_NOTICE,
        content_hash=recommendation_hash(r, view.links) if reviewer else None,
        stale_reasons=view.stale if reviewer else None,
        history=history(ctx, RecommendationReview, RecommendationReview.recommendation_id, r.id)
        if reviewer else None)


def roadmap(ctx: Context, scope: str) -> out.Roadmap:
    if scope == "draft" and not ctx.user.can("reviewer"):
        raise ApiError(403, "forbidden", "This needs the reviewer role")
    views = [v for v in recommendation_views(ctx) if scope == "draft" or v.published]
    plan = plan_roadmap([SimpleNamespace(
        category=v.rec.category, action=v.rec.action, review_status=v.rec.review_status,
        evidence_state="stale" if v.stale else "current", rec=v.rec) for v in views], ctx.config)

    def entries(items: list) -> list[out.RoadmapEntry]:
        return [out.RoadmapEntry(
            recommendation_id=i.rec.id, title=i.rec.title, area_label=AREA_LABELS[i.category],
            priority=i.rec.priority, review_status=i.review_status, timeline=i.rec.timeline,
            steps=[out.Step(**s) for s in i.rec.steps]) for i in items]

    return out.Roadmap(
        scope=scope, active=entries(plan.active), next_up=entries(plan.next_up),
        waiting=entries(plan.waiting),
        notice=("Draft for reviewers: includes recommendations nobody has approved. " if
                scope == "draft" else "")
        + "A proposal for discussion. Day 0 would be the day leadership approves an activity and "
          "names its owner. Nothing here has been agreed or scheduled.")


def decide(ctx: Context, rec_id: int,
           body: out.RecommendationDecision) -> out.RecommendationDecisionResult:
    rec = ctx.session.scalar(select(Recommendation).where(
        Recommendation.id == rec_id, Recommendation.is_current).with_for_update())
    if rec is None:
        raise not_found("Recommendation")
    links = links_for(ctx.session, [rec.id])[rec.id]
    digest = recommendation_hash(rec, links)
    check_decision(ctx, body, digest, rec.review_status)
    decision = DECISIONS[body.decision]
    if decision == "approved" and (reasons := stale_reasons(links, ctx.evidence)):
        raise ApiError(409, "stale_evidence",
                       "Some evidence is out of date, so this cannot be approved", reasons)
    applied = record_recommendation_decision(
        ctx.session, rec, digest, decision, ctx.user.email, body.comment, datetime.now(UTC),
        source="web", reviewer_user_id=ctx.user.user_id)
    ctx.session.flush()
    result = out.RecommendationDecisionResult(applied=applied, recommendation=detail(ctx, rec_id))
    ctx.commit()
    return result
