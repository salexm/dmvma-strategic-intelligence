"""HTTP routes: parameter validation, role requirement, and a call to a service function."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Request, Response
from sqlalchemy import text

from dmvma_intel.api import admin_data, evidence_data, recommendation_data, research_data
from dmvma_intel.api import schemas as out
from dmvma_intel.api.deps import Admin, Decider, Reviewer, Viewer
from dmvma_intel.api.errors import ErrorResponse
from dmvma_intel.api.methodology import describe

ERRORS: dict[int | str, dict] = {
    401: {"model": ErrorResponse, "description": "Not signed in, or the session expired"},
    403: {"model": ErrorResponse, "description": "Signed in, but not allowed"},
    422: {"model": ErrorResponse, "description": "The request is not valid"},
}
MISSING: dict[int | str, dict] = {
    404: {"model": ErrorResponse, "description": "Does not exist, or is not visible to you"}}
CONFLICT: dict[int | str, dict] = MISSING | {
    409: {"model": ErrorResponse, "description": "Changed, already decided, or not approvable"}}

PageNumber = Annotated[int, Query(ge=1, le=10_000)]
PageSize = Annotated[int, Query(ge=1, le=100)]
Id = Annotated[int, Query(ge=1, le=out.MAX_ID)]
PathId = Annotated[int, Path(ge=1, le=out.MAX_ID)]
# PostgreSQL text cannot hold NUL characters.
Search = Annotated[str | None, Query(max_length=100, pattern=r"^[^\x00]*$")]

public = APIRouter(tags=["Service"])
api = APIRouter(responses=ERRORS)
admin = APIRouter(prefix="/admin", tags=["Administration"], responses=ERRORS)


# --- Service ----------------------------------------------------------------------------------


@public.get("/health")
def health() -> out.Health:
    """The process is running. Does not touch the database."""
    return out.Health(status="ok")


@public.get("/ready", responses={503: {"model": ErrorResponse}})
def ready(request: Request) -> out.Health:
    """The database answers."""
    with request.app.state.engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return out.Health(status="ok")


@public.get("/meta")
def meta(request: Request) -> out.Meta:
    """Which environment this is. The interface shows ``demo_notice`` on every page."""
    settings = request.app.state.settings
    demo = settings.mode == "demo"
    return out.Meta(
        mode=settings.mode,
        demo_notice="Demonstration only. Every organization, finding, number and recommendation "
                    "here is invented." if demo else None,
        demo_reset_minutes=settings.demo_reset_minutes if demo else None,
        reviews_enabled=not demo or settings.demo_allow_reviews)


@api.get("/me", tags=["Service"])
def me(ctx: Viewer) -> out.Me:
    return out.Me(user_id=ctx.user.user_id, email=ctx.user.email, role=ctx.user.role)


# --- Reading (every role) ---------------------------------------------------------------------


@api.get("/overview", tags=["Overview"])
def overview(ctx: Viewer) -> out.Overview:
    """Key numbers, published priorities and limits. Draft counts are for reviewers only."""
    return research_data.overview(ctx)


@api.get("/organizations", tags=["Organizations"])
def organizations(
    ctx: Viewer, q: Search = None,
    tier: Annotated[list[out.TierFilter] | None, Query()] = None,
    geo_scope: Annotated[list[out.GeoScope] | None, Query()] = None,
    research_status: Annotated[list[out.ResearchStatus] | None, Query()] = None,
    shortlisted: bool | None = None, sort: research_data.SortKey = "rank",
    page: PageNumber = 1, page_size: PageSize = 25,
) -> out.Page[out.OrganizationSummary]:
    """Search and filter. Rank means relevance as a comparison, not quality."""
    return research_data.organizations(
        ctx, q=q, tiers=tier or [], geo=geo_scope or [], research=research_status or [],
        shortlisted=shortlisted, sort=sort, page=page, page_size=page_size)


@api.get("/organizations/{org_id}", tags=["Organizations"], responses=MISSING)
def organization(ctx: Viewer, org_id: PathId) -> out.OrganizationProfile:
    return research_data.organization(ctx, org_id)


@api.get("/benchmark", tags=["Benchmark"])
def benchmark(ctx: Viewer) -> out.Benchmark:
    """What approved evidence shows per organization and capability area."""
    return research_data.benchmark(ctx)


@api.get("/methodology", tags=["Benchmark"])
def methodology(ctx: Viewer) -> out.Methodology:
    """Plain-language meaning of every label, with the thresholds in use."""
    return describe(ctx.config)


@api.get("/findings", tags=["Findings"])
def findings(ctx: Viewer, org_id: Id | None = None, area: out.Area | None = None,
             page: PageNumber = 1, page_size: PageSize = 25) -> out.Page[out.PublishedFinding]:
    """Approved findings with their limits applied."""
    return evidence_data.published_page(ctx, org_id=org_id, area=area, page=page,
                                        page_size=page_size)


@api.get("/findings/{finding_id}", tags=["Findings"], responses=MISSING)
def finding(ctx: Viewer, finding_id: PathId) -> out.PublishedFinding:
    return evidence_data.published_one(ctx, finding_id)


@api.get("/recommendations", tags=["Recommendations"])
def recommendations(
    ctx: Viewer, published: bool | None = None,
    priority: Annotated[list[out.Level] | None, Query()] = None,
    confidence: Annotated[list[out.Level] | None, Query()] = None,
    area: Annotated[list[out.Area] | None, Query()] = None,
    review_status: Annotated[list[out.ReviewStatus] | None, Query()] = None,
    evidence_state: out.EvidenceState | None = None,
) -> list[out.RecommendationSummary]:
    """In priority order. Viewers only ever receive published recommendations."""
    return recommendation_data.listing(
        ctx, published=published, priorities=priority or [], confidences=confidence or [],
        areas=area or [], review=review_status or [], evidence_state=evidence_state)


@api.get("/recommendations/{recommendation_id}", tags=["Recommendations"], responses=MISSING)
def recommendation(ctx: Viewer, recommendation_id: PathId) -> out.RecommendationDetail:
    return recommendation_data.detail(ctx, recommendation_id)


@api.get("/roadmap", tags=["Recommendations"])
def roadmap(ctx: Viewer, scope: Literal["published", "draft"] = "published") -> out.Roadmap:
    """Proposed 30/60/90-day plan. The draft scope is for reviewers."""
    return recommendation_data.roadmap(ctx, scope)


# --- Review (reviewer, admin) -----------------------------------------------------------------


@api.get("/review/findings", tags=["Review"])
def review_queue(
    ctx: Reviewer, q: Search = None, org_id: Id | None = None,
    area: Annotated[list[out.Area] | None, Query()] = None,
    review_status: Annotated[list[out.ReviewStatus] | None, Query()] = None,
    ai_status: Annotated[list[out.AiStatus] | None, Query()] = None,
    review_priority: Annotated[list[Literal["P1", "P2", "P3"]] | None, Query()] = None,
    flagged: bool | None = None, page: PageNumber = 1, page_size: PageSize = 25,
) -> out.Page[out.ReviewQueueItem]:
    """All findings, undecided first, then by how much they need a human look."""
    return evidence_data.queue(
        ctx, q=q, org_id=org_id, areas=area or [], review=review_status or [],
        ai=ai_status or [], priorities=review_priority or [], flagged=flagged, page=page,
        page_size=page_size)


@api.get("/review/findings/{finding_id}", tags=["Review"], responses=MISSING)
def review_finding(ctx: Reviewer, finding_id: PathId) -> out.ReviewFinding:
    return evidence_data.review_one(ctx, finding_id)


@api.post("/review/findings/{finding_id}/decision", tags=["Review"], responses=CONFLICT)
def decide_finding(ctx: Decider, finding_id: PathId,
                   body: out.FindingDecision) -> out.FindingDecisionResult:
    """Approve or reject one finding under your own name. The history is append-only."""
    return evidence_data.decide(ctx, finding_id, body)


@api.post("/review/recommendations/{recommendation_id}/decision", tags=["Review"],
          responses=CONFLICT)
def decide_recommendation(
    ctx: Decider, recommendation_id: PathId, body: out.RecommendationDecision,
) -> out.RecommendationDecisionResult:
    """Accept or reject a recommendation as advice. Not an implementation decision."""
    return recommendation_data.decide(ctx, recommendation_id, body)


@api.get("/research/runs", tags=["Research operations"])
def research_runs(ctx: Reviewer, dry_run: bool | None = None, page: PageNumber = 1,
                  page_size: PageSize = 25) -> out.Page[out.ResearchRun]:
    return research_data.runs(ctx, dry_run=dry_run, page=page, page_size=page_size)


@api.get("/research/usage", tags=["Research operations"])
def research_usage(ctx: Reviewer) -> out.Usage:
    """Recorded Firecrawl credits, estimated OpenAI cost and cache use. Read-only."""
    return research_data.usage(ctx)


@api.get("/research/freshness", tags=["Research operations"])
def research_freshness(ctx: Reviewer) -> out.Freshness:
    return research_data.freshness(ctx)


# --- Administration (admin; this router does not exist in the demo) ---------------------------


@admin.get("/users")
def users(ctx: Admin) -> list[out.UserAccess]:
    return admin_data.users(ctx)


@admin.get("/role-events")
def role_events(ctx: Admin) -> list[out.RoleEvent]:
    return admin_data.events(ctx)


@admin.put("/users/{user_id}/role", responses=CONFLICT)
def change_role(ctx: Admin, user_id: uuid.UUID, body: out.RoleChange) -> out.UserAccess:
    """Takes effect on the user's next request. You cannot change your own role."""
    return admin_data.change_role(ctx, user_id, body.role)


@admin.delete("/users/{user_id}", status_code=204, responses=CONFLICT)
def remove_access(ctx: Admin, user_id: uuid.UUID) -> Response:
    """Removes access immediately. The sign-in account itself is managed on the command line."""
    admin_data.remove(ctx, user_id)
    return Response(status_code=204)
