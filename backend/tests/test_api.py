"""Web API on a real database through the restricted login: roles, reading, reviewing, errors."""

from __future__ import annotations

import json
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select, text

from dmvma_intel.api import guard
from dmvma_intel.api.app import create_app
from dmvma_intel.db import session_scope
from dmvma_intel.models import (
    Finding,
    FindingLink,
    FindingReview,
    Organization,
    Recommendation,
    RecommendationReview,
    ResearchRun,
    UsageRecord,
    UserRoleEvent,
)

from .api_support import (
    LOGIN,
    STRANGER,
    USERS,
    Api,
    code,
    email,
    internal_api,
    internal_settings,
    login_url,
    prepare_internal,
    token,
    verifier,
)
from .test_phase5 import SECRET_NEED, World, _book, _run, world  # noqa: F401

pytestmark = pytest.mark.integration
FUND = "funding_resilience"


@pytest.fixture
def api(db, tmp_path) -> Api:
    client = internal_api(db, tmp_path)
    yield client
    client.app.state.engine.dispose()


@pytest.fixture
def ids(db, world):
    """Four approved findings, one draft recommendation, one unreviewed finding."""
    found = world.seed_focus()
    _run(db, _book(found))
    found.pending = world.finding("river", "marketing_outreach", "Clips are posted weekly.",
                                  approved=False)
    return found


def _rec(api: Api) -> dict:
    return api.ok("/recommendations", as_="reviewer")[0]


def _decide_rec(api: Api, decision: str = "approve", *, as_: str = "reviewer", **kw):
    rec = api.ok(f"/recommendations/{_rec(api)['id']}", as_=as_)
    body = {"decision": decision, "content_hash": rec["content_hash"],
            "expected_status": rec["review_status"]} | kw
    return api.post(f"/review/recommendations/{rec['id']}/decision", body, as_=as_)


def _finding_body(api: Api, fid: int, decision: str = "approve", **kw) -> dict:
    f = api.ok(f"/review/findings/{fid}", as_="reviewer")
    return {"decision": decision, "content_hash": f["content_hash"],
            "expected_status": f["review_status"]} | kw


def _decide(api: Api, fid: int, decision: str = "approve", *, as_: str = "reviewer", **kw):
    return api.post(f"/review/findings/{fid}/decision", _finding_body(api, fid, decision, **kw),
                    as_=as_)


# --- Who may call what ------------------------------------------------------------------------

PUBLIC = {"/health", "/ready", "/meta", "/openapi.json"}
MINIMUM_ROLE = {
    "GET /me": "viewer", "GET /overview": "viewer", "GET /organizations": "viewer",
    "GET /organizations/{org_id}": "viewer", "GET /benchmark": "viewer",
    "GET /methodology": "viewer", "GET /findings": "viewer",
    "GET /findings/{finding_id}": "viewer", "GET /recommendations": "viewer",
    "GET /recommendations/{recommendation_id}": "viewer", "GET /roadmap": "viewer",
    "GET /review/findings": "reviewer", "GET /review/findings/{finding_id}": "reviewer",
    "POST /review/findings/{finding_id}/decision": "reviewer",
    "POST /review/recommendations/{recommendation_id}/decision": "reviewer",
    "GET /research/runs": "reviewer", "GET /research/usage": "reviewer",
    "GET /research/freshness": "reviewer", "GET /admin/users": "admin",
    "GET /admin/role-events": "admin", "PUT /admin/users/{user_id}/role": "admin",
    "DELETE /admin/users/{user_id}": "admin",
}


def test_every_route_enforces_its_role(api: Api) -> None:
    """Built from the live schema: a new route without a decision here fails the test."""
    schema = api.app.openapi()["paths"]
    routes = {f"{m.upper()} {p.removeprefix('/api/v1')}" for p, ops in schema.items()
              for m in ops}
    assert routes - {f"GET {p}" for p in PUBLIC} == set(MINIMUM_ROLE)
    rank = ("viewer", "reviewer", "admin")
    for route, minimum in MINIMUM_ROLE.items():
        method, path = route.split(" ")
        path = path.replace("{user_id}", str(STRANGER))
        path = re.sub(r"\{\w+\}", "999999", path)
        body = {"json": {}} if method in ("POST", "PUT") else {}
        assert api.call(method, path, as_=None, **body).status_code == 401, route
        no_access = api.call(method, path, bearer=token(STRANGER), **body)
        assert (no_access.status_code, code(no_access)) == (403, "no_access"), route
        for role in rank:
            status = api.call(method, path, as_=role, **body).status_code
            allowed = rank.index(role) >= rank.index(minimum)
            assert (status != 403) == allowed, (route, role, status)


def test_public_routes_reveal_nothing(api: Api) -> None:
    assert api.ok("/health", as_=None) == api.ok("/ready", as_=None) == {"status": "ok"}
    assert api.ok("/meta", as_=None) == {"mode": "internal", "demo_notice": None,
                                         "demo_reset_minutes": None, "reviews_enabled": True}


def test_role_changes_apply_to_tokens_already_issued(db, api: Api) -> None:
    bearer = token(USERS["reviewer"], app_metadata={"role": "admin"}, user_role="admin")
    assert api.ok("/me", bearer=bearer)["role"] == "reviewer"  # claims in the token mean nothing
    with db.begin() as conn:
        conn.execute(text("DELETE FROM user_roles WHERE role = 'reviewer'"))
    assert code(api.get("/me", bearer=bearer)) == "no_access"


# --- Startup and transport --------------------------------------------------------------------


def test_api_refuses_unsafe_databases(db, tmp_path) -> None:
    owner = db.url.render_as_string(hide_password=False)
    restricted = prepare_internal(db)
    with pytest.raises(guard.UnsafeEnvironment, match="bypass"):
        create_app(internal_settings(owner), root=tmp_path, verifier=verifier())
    for wrong in ("UPDATE app_environment SET mode = 'demo'", "DELETE FROM app_environment"):
        with db.begin() as conn:
            conn.execute(text(wrong))
        with pytest.raises(guard.UnsafeEnvironment, match="marked"):
            create_app(internal_settings(restricted), root=tmp_path, verifier=verifier())


def test_only_this_computer_can_connect(api: Api) -> None:
    remote = Api(api.app, client=("192.168.1.20", 5000)).get("/health", as_=None)
    assert (remote.status_code, code(remote)) == (403, "local_only")
    # A forwarded address is a claim by the caller, so it cannot turn a remote call local.
    spoofed = Api(api.app, client=("192.168.1.20", 5000)).get(
        "/health", as_=None, headers={"X-Forwarded-For": "127.0.0.1"})
    assert spoofed.status_code == 403
    assert api.get("/health", as_=None, headers={"Host": "evil.example.org"}).status_code == 400


def test_headers_body_limits_and_cors(db, tmp_path) -> None:
    api = internal_api(db, tmp_path, cors_origins=["http://127.0.0.1:5173"])
    response = api.get("/me", headers={"Origin": "http://127.0.0.1:5173"})
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
    other = api.get("/me", headers={"Origin": "https://evil.example.org"})
    assert "access-control-allow-origin" not in other.headers
    path = "/review/findings/1/decision"
    big = api.call("POST", path, as_="reviewer", content=b"x" * 70_000)
    assert (big.status_code, code(big)) == (413, "too_large")
    chunked = api.call("POST", path, as_="reviewer", content=iter([b"{}"]))
    assert (chunked.status_code, code(chunked)) == (411, "length_required")
    api.app.state.engine.dispose()


def test_errors_share_one_format_and_never_echo_input(api: Api, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="dmvma_intel.api"):
        cases = [
            (api.get("/nothing-here"), 404), (api.call("POST", "/me"), 405),
            (api.get("/organizations", params={"page": "hello-secret"}), 422),
            (api.get("/organizations", params={"q": "secret\x00"}), 422),
            (api.get("/organizations", params={"tier": "hello-secret"}), 422),
            (api.get(f"/organizations/{2**70}"), 422), (api.get("/organizations/0"), 422),
            (api.get("/findings", params={"org_id": 2**63}), 422),
            (api.post("/review/findings/1/decision", {"comment": "hello-secret"},
                      as_="reviewer"), 422),
            (api.get("/organizations", params={"q": "hello-secret"}), 200),
        ]
    for response, status in cases:
        assert response.status_code == status, response.text
        if status != 200:
            body = response.json()
            assert set(body) == {"error", "request_id"} and "secret" not in response.text
            assert body["request_id"] == response.headers["x-request-id"]
    logged = " ".join(str(r.__dict__) for r in caplog.records)
    assert "secret" not in logged and "Bearer" not in logged and email("viewer") not in logged


def test_database_failure_is_hidden(db, api: Api) -> None:
    with db.begin() as conn:
        conn.execute(text("REVOKE SELECT ON source_pages FROM dmvma_api"))
    try:
        denied = api.get("/organizations")
        assert (denied.status_code, code(denied)) == (403, "forbidden")
        assert "source_pages" not in denied.text
    finally:
        with db.begin() as conn:
            conn.execute(text("GRANT SELECT ON source_pages TO dmvma_api"))


# --- What each role sees ----------------------------------------------------------------------


def test_viewers_never_see_drafts_not_even_a_number(api: Api, ids) -> None:
    rec = _rec(api)
    assert rec["review_status"] == "pending" and rec["published"] is False
    assert api.ok("/recommendations") == []
    assert code(api.get(f"/recommendations/{rec['id']}")) == "not_found"
    assert code(api.get("/roadmap", params={"scope": "draft"})) == "forbidden"
    assert api.ok("/roadmap")["active"] == []
    stats = api.ok("/overview")["recommendations"]
    assert (stats["published"], stats["awaiting_review"], stats["approved_but_stale"],
            stats["rejected"]) == (0, None, None, None)
    assert api.ok("/overview", as_="reviewer")["recommendations"]["awaiting_review"] == 1
    assert api.ok("/roadmap", as_="reviewer", params={"scope": "draft"})["active"]
    assert api.ok("/roadmap", as_="reviewer")["active"] == []  # the leadership view has no drafts
    # Unreviewed findings: hidden as "not found", never "forbidden".
    assert code(api.get(f"/findings/{ids.pending}")) == "not_found"
    assert ids.pending not in [f["id"] for f in api.ok("/findings")["items"]]
    everything = "".join(api.get(p).text for p in (
        "/overview", "/benchmark", "/findings", "/organizations", "/recommendations",
        f"/organizations/{api.ok('/findings')['items'][0]['org_id']}", "/roadmap"))
    assert rec["title"] not in everything and "Clips are posted weekly" not in everything


def test_published_recommendation_shows_evidence_and_dmvma_reasoning(api: Api, ids) -> None:
    assert _decide_rec(api).status_code == 200
    [summary] = api.ok("/recommendations")
    detail = api.ok(f"/recommendations/{summary['id']}")
    assert summary["published"] and detail["needs"] and detail["relevance"]
    cited = {c["finding_id"] for c in detail["citations"]}
    assert cited == {ids.dues, ids.tier, ids.lake} == set(detail["finding_ids"])
    assert all(api.ok(f"/findings/{i}")["source_url"].startswith("https://") for i in cited)
    assert "not a decision to carry it out" in detail["decision_notice"]
    assert detail["content_hash"] is detail["stale_reasons"] is detail["history"] is None
    assert email("reviewer") not in api.get(f"/recommendations/{summary['id']}").text
    assert api.ok("/overview")["priorities"][0]["id"] == summary["id"]


def test_every_role_gets_the_same_published_view(api: Api, ids) -> None:
    _decide_rec(api)
    for path in ("/benchmark", "/findings", "/methodology", "/organizations", "/roadmap"):
        assert api.ok(path) == api.ok(path, as_="reviewer") == api.ok(path, as_="admin"), path


def test_amounts_stay_masked_everywhere_in_the_published_view(api: Api, ids) -> None:
    body = api.get(f"/findings/{ids.tier}").text + api.get("/benchmark").text \
        + api.get("/findings").text
    assert "$17" not in body and "$83" not in body
    assert "$17" in api.get(f"/review/findings/{ids.tier}", as_="reviewer").text


def test_unknown_stays_unknown(api: Api, ids) -> None:
    bench = api.ok("/benchmark")
    cells = {(c["org_name"], c["area"]): c for c in bench["cells"]}
    empty = cells["Riverbend Music Alliance", "marketing_outreach"]  # only an unreviewed finding
    assert (empty["state"], empty["confidence"], empty["maturity"], empty["coverage"]) == (
        "unknown", None, None, "none")
    assert empty["unreviewed_findings"] == 1 and empty["finding_ids"] == []
    assert "does not mean the organization does nothing" in " ".join(bench["notes"])
    hill = next(o for o in api.ok("/organizations")["items"] if o["name"].startswith("Hillside"))
    assert (hill["tier"], hill["rank"], hill["relevance_score"], hill["last_seen"],
            hill["website"], hill["research_status"]) == (None, None, None, None, None,
                                                          "not_researched")
    statuses = {c["value"]: c["count"] for c in
                api.ok("/overview")["organizations"]["by_research_status"]}
    assert statuses == {"reviewed": 2, "awaiting_review": 0, "pages_collected": 0,
                        "manual_research": 0, "not_researched": 1}
    assert "research gap" in api.ok(f"/organizations/{hill['id']}")["notes"][0]


def test_profile_text_is_never_in_the_benchmark(api: Api, ids) -> None:
    needs = api.ok(f"/recommendations/{_rec(api)['id']}", as_="reviewer")["needs"]
    assert SECRET_NEED in str(needs)  # present where it belongs: in the recommendation
    for path in ("/benchmark", "/overview", "/methodology"):
        body = api.get(path, as_="admin").text
        assert SECRET_NEED not in body and "Synthetic giving tiers" not in body


# --- Organizations ----------------------------------------------------------------------------


@pytest.fixture
def many(db) -> None:
    tiers = ("core_peer", "potential_partner", None)
    with session_scope(db) as s:
        for n in range(30):
            s.add(Organization(
                canonical_name=f"Invented Choir {n:02d}", normalized_name=f"invented choir {n:02d}",
                aliases=["100%_Chorus"] if n == 7 else [], tier=tiers[n % 3],
                geo_scope="national" if n % 2 else "dmv", is_shortlisted=n < 5,
                relevance_score=None if n % 3 == 2 else 1 + n / 100,
                website_url="javascript:alert(1)" if n == 3 else f"https://c{n}.example.org",
                inventory_row={"notes": "PRIVATE-ROW"}, data_conflicts=["PRIVATE-CONFLICT"]))
        s.add(Organization(canonical_name="Own Network", normalized_name="own network",
                           is_reference=True))


def test_organizations_filter_sort_and_page(api: Api, many) -> None:
    def names(**params) -> list[str]:
        return [o["name"] for o in api.ok("/organizations", params=params)["items"]]

    first = api.ok("/organizations", params={"page_size": 12})
    assert (first["total"], len(first["items"]), first["page"]) == (30, 12, 1)
    pages = [names(page=p, page_size=12) for p in (1, 2, 3, 4)]
    assert [len(p) for p in pages] == [12, 12, 6, 0]
    assert len({n for p in pages for n in p}) == 30  # nothing repeated or skipped
    ranked = [o["rank"] for p in (1, 2) for o in
              api.ok("/organizations", params={"page": p, "page_size": 15})["items"]]
    assert ranked[:20] == list(range(1, 21)) and set(ranked[20:]) == {None}
    assert names(sort="name", page_size=2) == ["Invented Choir 00", "Invented Choir 01"]
    assert api.ok("/organizations", params={"tier": ["core_peer", "potential_partner"],
                                            "geo_scope": "dmv"})["total"] == 10
    assert api.ok("/organizations", params={"shortlisted": True})["total"] == 5
    assert api.ok("/organizations", params={"tier": "unclassified"})["total"] == 10
    assert names(q="choir 07") == ["Invented Choir 07"]
    assert names(q="%") == names(q="_") == names(q="100%_") == ["Invented Choir 07"]
    assert names(q="' OR 1=1 --") == [] and names(q="Own Network") == []
    for bad in ({"page": 0}, {"page_size": 101}, {"q": "x" * 101}, {"sort": "score"}):
        assert api.get("/organizations", params=bad).status_code == 422
    body = api.get("/organizations", params={"page_size": 100}, as_="admin").text
    assert "PRIVATE" not in body and "javascript" not in body


# --- Reviewing findings -----------------------------------------------------------------------


def test_finding_approval_records_the_signed_in_person(db, api: Api, ids) -> None:
    result = _decide(api, ids.pending, comment="Seen on the page",
                     qualifications=[{"tag": "Q-NO-OUTCOME"}])
    assert result.status_code == 200, result.text
    assert result.json()["applied"] and result.json()["finding"]["used_in_benchmark"]
    [event] = result.json()["finding"]["history"]
    assert (event["reviewer"], event["reviewer_user_id"], event["via"], event["decision"]) == (
        email("reviewer"), str(USERS["reviewer"]), "web", "approved")
    assert "[Q-NO-OUTCOME]" in event["note"] and "Seen on the page" in event["note"]
    assert api.ok(f"/findings/{ids.pending}")["caveats"]  # visible to viewers, limits attached
    with session_scope(db) as s:
        row = s.scalars(select(FindingReview).order_by(FindingReview.id.desc()).limit(1)).one()
        assert (row.reviewer_user_id, row.reviewer) == (USERS["reviewer"], email("reviewer"))
    assert api.post(f"/review/findings/{ids.pending}/decision", {
        **_finding_body(api, ids.pending), "reviewer": "someone@example.org"},
        as_="reviewer").status_code == 422  # nobody can name the reviewer


def test_admin_can_review_under_their_own_name(api: Api, ids) -> None:
    result = _decide(api, ids.pending, as_="admin").json()
    assert result["finding"]["reviewed_by"] == email("admin")


def test_finding_decisions_are_checked_against_what_was_read(db, api: Api, ids) -> None:
    body = _finding_body(api, ids.pending)
    path = f"/review/findings/{ids.pending}/decision"
    changed = api.post(path, body | {"content_hash": "0" * 64}, as_="reviewer")
    assert (changed.status_code, code(changed)) == (409, "content_changed")
    assert api.post(path, body, as_="admin").status_code == 200
    late = api.post(path, body | {"decision": "reject", "reason": "outdated"}, as_="reviewer")
    assert (late.status_code, code(late)) == (409, "already_decided")
    again = api.post(path, _finding_body(api, ids.pending), as_="admin")
    assert again.status_code == 200 and again.json()["applied"] is False
    assert len(again.json()["finding"]["history"]) == 1  # the same decision is not logged twice
    assert code(api.post("/review/findings/99999/decision", body, as_="reviewer")) == "not_found"


@pytest.mark.parametrize("change,blocker", [
    ({"stage_a_passed": False, "char_start": None, "char_end": None}, "Stage A"),
    ({"evidence_state": "stale"}, "stale evidence")])
def test_unverifiable_findings_cannot_be_approved(db, api: Api, ids, change, blocker) -> None:
    with session_scope(db) as s:
        f = s.get(Finding, ids.pending)
        for k, v in change.items():
            setattr(f, k, v)
        if not f.stage_a_passed:
            f.auto_status = "needs_review"
    refused = _decide(api, ids.pending)
    assert (refused.status_code, code(refused)) == (409, "cannot_approve")
    assert blocker in api.ok(f"/review/findings/{ids.pending}", as_="reviewer")["approval_blocker"]
    assert _decide(api, ids.pending, "reject", reason="outdated").status_code == 200


def test_review_notes_must_be_enforceable(api: Api, ids, world) -> None:
    other_org = ids.lake
    cases = {
        "reason_required": dict(decision="reject"),
        "unknown_qualification": dict(qualifications=[{"tag": "Q-MADE-UP"}]),
        "qualification_required": dict(comment="Looks fine"),
        "invalid_comment": dict(comment="see [Q-HIST] x", qualifications=[{"tag": "Q-HIST"}]),
    }
    for expected, kw in cases.items():
        response = _decide(api, ids.pending, **kw)
        assert (response.status_code, code(response)) == (422, expected)
    ref_tag = next(t["tag"] for t in api.ok("/methodology")["qualification_tags"]
                   if t["takes_refs"])
    for refs in ([], [ids.pending], [other_org], [99999]):
        response = _decide(api, ids.pending, qualifications=[{"tag": ref_tag, "refs": refs}])
        assert code(response) == "invalid_references", refs
    fine = _decide(api, ids.pending, qualifications=[{"tag": ref_tag, "refs": [ids.dues]}])
    assert fine.status_code == 200, fine.text
    assert f"#{ids.dues}" in fine.json()["finding"]["review_note"]


def test_rejecting_cited_evidence_unpublishes_the_recommendation(api: Api, ids) -> None:
    _decide_rec(api)
    rec_id = api.ok("/recommendations")[0]["id"]
    result = _decide(api, ids.dues, "reject", reason="not_supported_by_source").json()
    [hit] = result["affected_recommendations"]
    assert hit["recommendation_id"] == rec_id and f"#{ids.dues}" in hit["stale_reasons"][0]
    assert api.ok("/recommendations") == []  # gone for viewers at once
    assert api.get(f"/recommendations/{rec_id}").status_code == 404
    stale = api.ok(f"/recommendations/{rec_id}", as_="reviewer")
    assert (stale["evidence_state"], stale["review_status"], stale["published"]) == (
        "stale", "approved", False)
    assert api.ok("/overview", as_="reviewer")["recommendations"]["approved_but_stale"] == 1
    refused = _decide_rec(api)
    assert (refused.status_code, code(refused)) == (409, "stale_evidence")
    assert refused.json()["error"]["details"] == stale["stale_reasons"]


def test_simultaneous_decisions_do_not_overwrite_each_other(api: Api, ids) -> None:
    approve = _finding_body(api, ids.pending)
    reject = approve | {"decision": "reject", "reason": "outdated"}
    path = f"/review/findings/{ids.pending}/decision"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda c: api.post(path, c[0], as_=c[1]),
                                [(approve, "reviewer"), (reject, "admin")]))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert len(api.ok(f"/review/findings/{ids.pending}", as_="reviewer")["history"]) == 1


def test_queue_filters_and_order(db, api: Api, ids, world) -> None:
    extra = world.finding("lake", "marketing_outreach", "A poster wall shows 50% off_days.",
                          excerpt="A poster wall shows offers.", approved=False,
                          flags=["judge_overstates"], auto_status="partial")
    with session_scope(db) as s:
        s.add(FindingLink(finding_id=ids.pending, other_id=extra, kind="possible_duplicate",
                          detail={"explanations": ["Invented"]}))

    def queue(**params) -> list[int]:
        return [i["id"] for i in
                api.ok("/review/findings", as_="reviewer", params=params)["items"]]

    assert set(queue()[:2]) == {ids.pending, extra} and len(queue()) == 6  # undecided first
    assert queue(flagged=True) == queue(ai_status="partial") == queue(q="50%") == [extra]
    assert queue(q="off_days") == [extra] and queue(q="zzz") == []
    assert set(queue(review_status="approved")) == {ids.dues, ids.tier, ids.lake, ids.past}
    assert len(queue(page=2, page_size=4)) == 2
    detail = api.ok(f"/review/findings/{ids.pending}", as_="reviewer")
    assert detail["related"][0]["finding_id"] == extra
    [evidence] = detail["evidence"]
    assert evidence["excerpt"] == "Clips are posted weekly."
    assert evidence["context_before"].startswith("Welcome") and "end" in evidence["context_after"]


# --- Reviewing recommendations ----------------------------------------------------------------


def test_recommendation_decisions(db, api: Api, ids) -> None:
    wrong = _decide_rec(api, content_hash="0" * 64)
    assert code(wrong) == "content_changed"
    assert _decide_rec(api, comment="Agreed as advice").json()["applied"]
    assert code(_decide_rec(api, "reject", expected_status="pending")) == "already_decided"
    assert _decide_rec(api, "reject", as_="admin").status_code == 200
    detail = api.ok(f"/recommendations/{_rec(api)['id']}", as_="reviewer")
    assert [(h["decision"], h["previous_status"], h["reviewer"], h["reviewer_user_id"])
            for h in detail["history"]] == [
        ("rejected", "approved", email("admin"), str(USERS["admin"])),
        ("approved", "pending", email("reviewer"), str(USERS["reviewer"]))]
    assert api.ok("/recommendations") == []
    assert _decide_rec(api, qualifications=[]).status_code == 422  # not part of this form


def test_edited_text_is_unpublished_and_old_versions_cannot_be_decided(db, api: Api, ids) -> None:
    _decide_rec(api)
    with session_scope(db) as s:
        s.scalars(select(Recommendation)).one().summary = "Quietly changed."
    assert api.ok("/recommendations") == []
    with session_scope(db) as s:
        rec = s.scalars(select(Recommendation)).one()
        rec.is_current, rec.inactive_reason, rec_id = False, "superseded", rec.id
    path = f"/review/recommendations/{rec_id}/decision"
    body = {"decision": "approve", "content_hash": "0" * 64, "expected_status": "approved"}
    assert api.post(path, body, as_="admin").status_code == 404


def test_reading_never_writes(db, api: Api, ids) -> None:
    def state() -> list:
        with db.connect() as conn:
            return [conn.execute(text(q)).all() for q in (
                "SELECT id, review_status, updated_at FROM findings ORDER BY id",
                "SELECT id, review_status, evidence_state FROM recommendations",
                "SELECT count(*) FROM finding_reviews", "SELECT count(*) FROM usage_records",
                "SELECT count(*) FROM research_runs")]
    before = state()
    for path in api.app.openapi()["paths"]:
        if "{" not in path:
            api.get(path.removeprefix("/api/v1"), as_="admin")
    assert state() == before


# --- Research operations ----------------------------------------------------------------------


def test_usage_keeps_planned_cached_and_real_requests_apart(db, api: Api) -> None:
    with session_scope(db) as s:
        run = ResearchRun(kind="research", status="succeeded", dry_run=False,
                          triggered_by="C:/Users/someone", config={"path": "C:/secret"},
                          caps={"firecrawl_credits": 9, "note": "text"},
                          counts={"pages": 2, "org": "Named"})
        s.add(run)
        s.flush()
        base = dict(run_id=run.id, provider="firecrawl", operation="scrape", succeeded=True)
        s.add_all([UsageRecord(**base, dry_run=False, cache_hit=False, credits=2),
                   UsageRecord(**base, dry_run=False, cache_hit=True, credits=0),
                   UsageRecord(**base, dry_run=True, cache_hit=False, credits=50)])
    usage = api.ok("/research/usage", as_="reviewer")
    assert usage["total"]["firecrawl_credits"] == 2 and usage["cache_hit_rate"] == 0.5
    [shown] = api.ok("/research/runs", as_="reviewer")["items"]
    assert shown["caps"] == {"firecrawl_credits": 9} and shown["counts"] == {"pages": 2}
    assert "C:/" not in json.dumps(shown)


def test_freshness(db, api: Api, ids) -> None:
    fresh = api.ok("/research/freshness", as_="reviewer")
    assert [o["org_name"] for o in fresh["organizations"]] and all(
        o["fresh"] for o in fresh["organizations"])
    with db.begin() as conn:
        conn.execute(text("UPDATE content_snapshots SET last_seen_at = now() - interval '2 years'"))
    assert not any(o["fresh"] for o in
                   api.ok("/research/freshness", as_="reviewer")["organizations"])


# --- Administration ---------------------------------------------------------------------------


def test_admins_manage_others_but_not_themselves(db, api: Api) -> None:
    def role(user: uuid.UUID, new: str):
        return api.call("PUT", f"/admin/users/{user}/role", as_="admin", json={"role": new})

    assert role(USERS["viewer"], "reviewer").json()["role"] == "reviewer"
    assert role(USERS["viewer"], "reviewer").status_code == 200  # no change, no second event
    assert role(USERS["viewer"], "owner").status_code == 422
    assert code(role(USERS["admin"], "viewer")) == "own_access"
    assert code(api.call("DELETE", f"/admin/users/{USERS['admin']}", as_="admin")) == "own_access"
    assert role(STRANGER, "viewer").status_code == 404  # accounts are created on the command line
    assert api.call("DELETE", f"/admin/users/{USERS['viewer']}", as_="admin").status_code == 204
    assert code(api.get("/me")) == "no_access"
    with session_scope(db) as s:
        events = [(e.actor_user_id, e.target_email, e.old_role, e.new_role)
                  for e in s.scalars(select(UserRoleEvent).order_by(UserRoleEvent.id))]
    assert events == [(USERS["admin"], email("viewer"), "viewer", "reviewer"),
                      (USERS["admin"], email("viewer"), "reviewer", None)]


def test_two_admins_cannot_remove_each_other(db, api: Api) -> None:
    with db.begin() as conn:
        conn.execute(text("UPDATE user_roles SET role = 'admin' WHERE role = 'reviewer'"))
    pairs = [("admin", "reviewer"), ("reviewer", "admin")]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda p: api.call(
            "DELETE", f"/admin/users/{USERS[p[1]]}", as_=p[0]).status_code, pairs))
    assert sorted(results) == [204, 403]
    with db.connect() as conn:
        assert conn.execute(text(
            "SELECT count(*) FROM user_roles WHERE role = 'admin'")).scalar() == 1


def test_no_decision_was_made_by_any_test_helper_directly(db, api: Api, ids) -> None:
    """The engine leaves recommendations as drafts: approval only ever comes from a person."""
    with session_scope(db) as s:
        assert s.scalars(select(Recommendation.review_status)).all() == ["pending"]
        assert s.scalar(select(func.count()).select_from(RecommendationReview)) == 0
    assert login_url(db.url.render_as_string(hide_password=False)).count(LOGIN) == 1
