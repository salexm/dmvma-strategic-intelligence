"""Build the public demo database. EVERYTHING HERE IS INVENTED.

    DEMO_OWNER_DATABASE_URL=... DEMO_API_PASSWORD=... python -m dmvma_intel.demo_seed

For a database on another machine, ``DEMO_DATABASE_CA_FILE`` names its CA certificate file.

A fictional arts network and fictional peers (theatre, dance, crafts), written from scratch for
this file. Nothing is read from ``.env``, ``private/``, ``data/`` or another database. The normal
engine then benchmarks the invented evidence and generates the recommendations, so the demo
shows the real workflow.

Refuses to touch a database that is marked internal, or that already holds unmarked data.
"""

from __future__ import annotations

import os
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.orm import Session

from dmvma_intel.api.auth import DemoSessions
from dmvma_intel.benchmark import ProfileMapping, build_benchmark, save_benchmark
from dmvma_intel.config import REPO_ROOT, load_benchmark_config
from dmvma_intel.db import session_scope
from dmvma_intel.dbsetup import (
    SetupError,
    close_web_api,
    ensure_login,
    mark_environment,
    tls_arguments,
)
from dmvma_intel.evidence import collect_evidence
from dmvma_intel.models import (
    CAPABILITY_AREAS,
    Base,
    ContentSnapshot,
    Finding,
    FindingAssessment,
    FindingEvidence,
    FindingLink,
    Organization,
    Recommendation,
    ResearchRun,
    SourcePage,
    UsageRecord,
    UserRole,
)
from dmvma_intel.normalize import normalize_name
from dmvma_intel.page_text import content_hash as snapshot_hash
from dmvma_intel.page_text import evidence_text
from dmvma_intel.profile import Capability, CapabilityItem, DmvmaProfile
from dmvma_intel.recommendations import (
    Playbook,
    PlaybookEntry,
    current_recommendations,
    generate,
    links_for,
    recommendation_hash,
    record_recommendation_decision,
)
from dmvma_intel.review import record_decision

REFERENCE = "Cedarvale Community Arts Network"
API_LOGIN = "dmvma_demo_api"
EMAILS = {"viewer": "demo.viewer@example.org", "reviewer": "demo.reviewer@example.org"}
ANALYST = "demo.analyst@example.org"  # fictional author of the baseline reviews

PLACES = ("Alderwick", "Brackenmoor", "Cindermere", "Dunhallow", "Eastwether", "Fennigan Vale",
          "Glimmerstrand", "Hollowbrook", "Inkwell Harbour", "Juniper Reach", "Kestrelford",
          "Larkspur Hollow")
KINDS = (("Dance Collective", "Dance"), ("Theatre Guild", "Theatre"),
         ("Craft Studios", "Craft"), ("Puppetry House", "Puppetry"), ("Mural Project", "Murals"))

ART, FUND, EVENT, CARE = CAPABILITY_AREAS[:4]
WEB, REACH, PARTNER, VOLUNTEER = CAPABILITY_AREAS[4:]
NO_OUTCOME, ADVERTISED = ("Q-NO-OUTCOME",), ("Q-ADVERTISED",)

# (peer index, area, claim, tags or None if unreviewed, options). Peers are the first six orgs.
FACTS: list[tuple[int, str, str, tuple[str, ...] | None, dict]] = [
    (0, ART, "Dancers nominated by fellow dancers are considered for the autumn stage award.",
     NO_OUTCOME, {}),
    (0, ART, "Past participants form an alumni circle that meets each season.", NO_OUTCOME, {}),
    (0, ART, "A weekend workshop teaches stage lighting to beginners.", NO_OUTCOME, {}),
    (0, EVENT, "Open-studio mixers are held on the first Tuesday of the month.", NO_OUTCOME, {}),
    (0, EVENT, "The annual gathering brings folk dancers together in June.", NO_OUTCOME, {}),
    (0, CARE, "Touring dancers can book mental health counseling through the collective.",
     NO_OUTCOME, {}),
    (0, FUND, "The town council renewed its operational funding for three seasons.", ("Q-HIST",),
     {"status": "historical"}),
    (1, ART, "Theatre alumni can borrow rehearsal rooms for a year after a course.",
     NO_OUTCOME, {}),
    (1, ART, "Performers are paid performance fees for school matinees.", NO_OUTCOME, {}),
    (1, FUND, "Friends of the guild pay annual dues.", ADVERTISED, {}),
    (1, FUND, "A supporter membership costs $31 every year.", ("Q-ADVERTISED", "Q-CURRENCY"),
     {"metrics": [{"value": "$31", "description": "yearly price"}]}),
    (1, EVENT, "Costume makers and actors meet at quarterly mixers.", NO_OUTCOME, {}),
    (1, CARE, "The guild follows up two weeks after a crew member asks for support.",
     ("Q-NO-OUTCOME", "Q-STATUS-UNKNOWN"), {}),
    (1, PARTNER, "Library partners lend space for script readings.", NO_OUTCOME, {}),
    (2, ART, "Potters nominated by a peer may show work in the spring window.", NO_OUTCOME, {}),
    (2, ART, "The studios report 214 kiln sessions in one season.", ("Q-SELF-REPORTED",),
     {"metrics": [{"value": "214", "description": "kiln sessions"}]}),
    (2, FUND, "A regional clay supplier sponsors the glaze lab.", NO_OUTCOME, {}),
    (2, FUND, "The county signed an operational funding agreement in 2021.", ("Q-HIST",),
     {"status": "historical"}),
    (2, CARE, "Members get access to primary care through a mobile clinic day.", NO_OUTCOME, {}),
    (2, WEB, "An artist directory lists each studio member with one photo.", NO_OUTCOME, {}),
    (3, ART, "Puppet makers receive one-to-one coaching before their first show.",
     NO_OUTCOME, {}),
    (3, EVENT, "Street parades are co-hosted with neighborhood bakeries.", NO_OUTCOME, {}),
    (3, FUND, "Monthly giving supports the puppet lending library.", ADVERTISED, {}),
    (3, CARE, "Stage crews can speak to vetted physiotherapists.", NO_OUTCOME, {}),
    (3, VOLUNTEER, "The spring parade relies on volunteers for route planning.", NO_OUTCOME, {}),
    (4, EVENT, "Mural walks connect painters to paid live performance slots.", NO_OUTCOME, {}),
    (4, REACH, "Newsletter features introduce one painter each week.", NO_OUTCOME, {}),
    (4, ART, "Mural leads take a career development course each winter.", NO_OUTCOME, {}),
    # Not reviewed yet: the review queue.
    (0, FUND, "Dancers' families run a bake stall that pays for costumes.", None, {}),
    (0, REACH, "Short rehearsal clips are posted every Friday.", None, {}),
    (0, VOLUNTEER, "Ushers can join with little or no experience.", None, {}),
    (1, EVENT, "The guild will open a rooftop stage next summer.", None,
     {"status": "planned", "ai": "partial", "flags": ["judge_status_mismatch"],
      "why": "The page announces a plan. The claim reads as if it were already open."}),
    (1, WEB, "Ticket holders can swap dates online.", None, {}),
    (1, ART, "Rehearsal rooms can be borrowed by former students for twelve months.", None,
     {"duplicate_of": "Theatre alumni can borrow rehearsal rooms for a year after a course."}),
    (2, PARTNER, "Three schools send classes to the wheel room.", None, {}),
    (2, ART, "The studios report 350 kiln sessions in one season.", None,
     {"metrics": [{"value": "350", "description": "kiln sessions"}],
      "conflicts_with": "The studios report 214 kiln sessions in one season.",
      "flags": ["metric_conflict"]}),
    (2, REACH, "The glaze recipe of the month is the most shared post.", None,
     {"ai": "unsupported", "flags": ["judge_overstates"],
      "why": "The page mentions a monthly recipe but says nothing about sharing."}),
    (3, EVENT, "Shadow plays tour village halls in winter.", None, {}),
    (3, PARTNER, "A clock museum stores the parade giants.", None, {}),
    (3, CARE, "A quiet tent is set up at every parade.", None, {"ai": "needs_review"}),
    (4, FUND, "Paint makers donate leftover stock.", None, {}),
    (4, VOLUNTEER, "Wall preparation can be done with little or no experience.", None,
     {"text_check": False, "ai": "needs_review", "flags": ["excerpt_not_found"]}),
    (4, EVENT, "A chalk weekend fills the market square.", None, {"stale": True}),
    (5, ART, "Beginners share a loom on Thursday evenings.", None, {}),
    (5, FUND, "A button auction pays for new looms.", None, {}),
    (5, EVENT, "The weaving fair moves to a barn this year.", None, {"status": "unknown"}),
]
REJECTED = {"The glaze recipe of the month is the most shared post.": "Not supported by source"}
# Approved, cited, then rejected again: leaves one approved recommendation out of date.
WITHDRAWN = "Friends of the guild pay annual dues."


def _profile() -> DmvmaProfile:
    items = {ART: [("Seasonal skill days", "implemented"), ("Past participant contact",
                                                            "unverified")],
             FUND: [("Town operating support", "under_development")],
             EVENT: [("Spring open studios", "implemented"), ("Monthly mixer", "planned")],
             CARE: [("Counseling contacts", "planned")]}
    return DmvmaProfile(
        version="demo-profile", approved=True, organization=REFERENCE, service_area="Cedarvale",
        mission_summary="An invented network for local makers and performers.",
        audiences=["makers", "performers"], operating_model="Volunteer network", scale="small",
        reference_text="Invented demo text.",
        capabilities={a: Capability(summary="Invented demo summary.", items=[
            CapabilityItem(name=n, status=s) for n, s in items.get(a, [])])
            for a in CAPABILITY_AREAS},
        constraints=["Only two volunteers can organize events at the same time",
                     "Most income arrives in one month of the year"],
        strategic_implications=["Keep former participants involved between seasons"])


VOLUNTEERS = {"kind": "constraint", "match": "Only two volunteers"}
INCOME = {"kind": "constraint", "match": "Most income arrives"}
RETURNING = {"kind": "hypothesis", "match": "Keep former participants"}


def _capability(area: str, name: str) -> dict[str, str]:
    return {"kind": "capability", "area": area, "match": name}


def _entries(ids: dict[str, int]) -> list[PlaybookEntry]:
    def cite(*starts: str) -> list[int]:
        return [next(i for claim, i in ids.items() if claim.startswith(s)) for s in starts]

    def entry(key: str, title: str, area: str, action: str, practices: list[str],
              findings: list[int], needs: list[dict], effort: str, feasibility: int,
              summary: str, benefit: str, step_texts: tuple[str, str, str]) -> PlaybookEntry:
        return PlaybookEntry.model_validate(dict(
            key=key, title=title, area=area, action=action, practices=practices,
            findings=findings, needs=needs, summary=summary,
            relevance=f"The network has a related gap. Peers describe something similar "
                      f"[#{findings[0]}].",
            overlap="Partly planned in this invented example. The new part is one named owner.",
            benefits=[benefit, "Might show whether people want this before more is built."],
            steps=[{"phase": p, "text": t}
                   for p, t in zip(("30", "60", "90"), step_texts, strict=True)],
            timeline="About 90 days for a first small round.", feasibility=feasibility,
            feasibility_reason="Invented judgement for the demo: small, but it needs an owner.",
            effort=effort, resources="One volunteer lead and a borrowed room.",
            risks=["The lead may leave halfway.", "Interest may be lower than hoped."],
            dependencies=["A named owner.", "A free room."],
            kpis=["Number of people who took part", "Number who came back"],
            limitations=["Peers describe the activity; nothing shows what it achieved."]))

    return [
        entry("alumni-circle", "Start a small circle for past participants", ART, "pilot",
              ["alumni_support"], cite("Past participants form", "Theatre alumni"),
              [RETURNING, VOLUNTEERS, _capability(ART, "Past participant contact")], "low", 3,
              "Invite people from earlier skill days to one relaxed evening each season.",
              "Could keep former participants in touch between seasons.",
              ("Name a host and list past participants who agreed to be contacted.",
               "Hold the first evening and ask what would bring people back.",
               "Decide whether to hold a second evening.")),
        entry("studio-mixer", "Try a mixer at the spring open studios", EVENT, "pilot",
              ["year_round_networking"], cite("Open-studio mixers", "Costume makers"),
              [VOLUNTEERS, _capability(EVENT, "Monthly mixer")], "low", 3,
              "Add one hour for makers to meet at an event that already takes place.",
              "May help makers find each other without adding another event.",
              ("Pick the date and one greeter.", "Invite makers from two disciplines.",
               "Count who came and who met someone new.")),
        entry("peer-award", "Let makers nominate each other for the window display", ART,
              "pilot", ["peer_nomination"], cite("Dancers nominated", "Potters nominated"),
              [RETURNING], "medium", 2,
              "Replace the committee's choice with short nominations from other makers.",
              "Could bring in names the committee does not know.",
              ("Write a five-line nomination form.", "Collect nominations for three weeks.",
               "Show the chosen work and review the process.")),
        entry("council-request", "Prepare one multi-season request to the town council", FUND,
              "partner", ["public_operating_support"],
              cite("The town council renewed", "The county signed"),
              [INCOME, _capability(FUND, "Town operating support")], "medium", 2,
              "Ask for steady support over several seasons instead of one-off event money.",
              "Might spread income more evenly over the year.",
              ("List costs that occur every month.", "Meet one council officer.",
               "Submit a two-page request.")),
        entry("counseling-card", "Print a card with counseling contacts for crews", CARE,
              "partner", ["access_to_care", "vetted_referral"],
              cite("Touring dancers", "Stage crews"),
              [_capability(CARE, "Counseling contacts"), VOLUNTEERS], "low", 2,
              "Agree with one provider who may be listed, then print a pocket card.",
              "May make it easier for crews to find a professional.",
              ("Ask one provider for permission.", "Check hours and languages.",
               "Hand out cards at two events.")),
        entry("yearly-friends", "Test yearly dues for friends of the network", FUND, "pilot",
              ["paid_membership", "recurring_payments"],
              cite("Friends of the guild", "Monthly giving supports", "A supporter membership"),
              [INCOME], "medium", 2,
              "Offer one simple yearly option and see whether friends renew.",
              "Could add some income outside the busy month.",
              ("Choose one price and one thank-you.", "Offer it to thirty friends.",
               "Count sign-ups and questions.")),
        entry("fee-report", "Publish what performers are paid, once a year", ART, "monitor",
              ["performance_fees_paid"], cite("Performers are paid"), [VOLUNTEERS],
              "medium", 1,
              "Wait until payments are recorded in one place, then publish a single number.",
              "Could build trust with performers.",
              ("Agree where payments are recorded.", "Record one season.",
               "Review whether the record is complete.")),
    ]


# key -> decision in the baseline. Everything else stays a draft for the visitor to review.
DECISIONS = {"alumni-circle": "approved", "studio-mixer": "approved",
             "council-request": "approved", "yearly-friends": "approved",
             "fee-report": "rejected"}


def _seed_organizations(s: Session, rng: random.Random, now: datetime) -> list[int]:
    s.add(Organization(canonical_name=REFERENCE, normalized_name=normalize_name(REFERENCE),
                       is_reference=True, website_url="https://cedarvale.example.org"))
    ids = []
    names = [(f"{place} {kind}", field) for kind, field in KINDS for place in PLACES]
    rng.shuffle(names)
    weights = {"mission_alignment": .25, "audience_overlap": .2, "geographic_relevance": .15,
               "program_overlap": .25, "operating_model": .1, "organizational_scale": .05}
    for n, (name, field) in enumerate(names):
        known = {k: rng.randint(0, 3) if n >= 12 else rng.randint(2, 3) for k in weights}
        if n % 4 == 3:
            known["organizational_scale"] = None
        total = sum(w for k, w in weights.items() if known[k] is not None)
        score = sum(w * known[k] for k, w in weights.items() if known[k] is not None) / total
        tier = ("core_peer" if score >= 2.4 else "strategic_benchmark" if score >= 2 else
                "capability_analog" if score >= 1.6 else "potential_partner" if score >= 1.2
                else "low_relevance")
        slug = normalize_name(name).replace(" ", "-")
        org = Organization(
            canonical_name=name, normalized_name=normalize_name(name),
            website_url=f"https://{slug}.example.org", website_domain=f"{slug}.example.org",
            location_raw=name.rsplit(" ", 2)[0] + " (fictional)", org_type=field,
            geo_scope=rng.choice(("us_regional", "national", "international", "unknown")),
            mission=f"An invented {field.lower()} organization used only in this demo.",
            relevance_score=round(score, 4), relevance_coverage=round(total, 4),
            ranking_version="rules-demo", tier=tier, tier_source="auto", is_shortlisted=n < 14,
            is_pilot=n < 6, research_mode="manual" if n in (20, 33) else "automated",
            operating_status="historical" if n == 41 else "active" if n < 14 else "unknown",
            criterion_scores={k: {"score": v, "weight": weights[k], "evidence": [],
                                  "note": None if v is not None else "Not known"}
                              for k, v in known.items()},
            relevance_explanation={"tier_reason": "Invented scores for the demo"})
        s.add(org)
        s.flush()
        ids.append(org.id)
    for i in ids[6:14]:  # visited, but nothing extracted yet
        _page(s, i, "about", "Welcome.\n\nThis invented page has no findings.",
              now - timedelta(days=rng.randint(2, 70)), None)
    return ids


def _page(s: Session, org_id: int, slug: str, markdown: str, seen: datetime,
          run_id: int | None, *, excluded: str | None = None) -> ContentSnapshot:
    domain = s.get_one(Organization, org_id).website_domain
    url = f"https://{domain}/{slug}"
    page = SourcePage(org_id=org_id, url=url, normalized_url=url, page_type="programs",
                      discovered_via="map", fetch_status="ok", first_seen_at=seen,
                      last_scraped_at=seen, last_attempt_at=seen, excluded_reason=excluded)
    s.add(page)
    s.flush()
    snap = ContentSnapshot(page_id=page.id, run_id=run_id, fetched_at=seen, last_seen_at=seen,
                           http_status=200, content_hash=snapshot_hash(markdown),
                           title=slug.replace("-", " ").capitalize(), markdown=markdown,
                           char_count=len(markdown), source_url=url)
    s.add(snap)
    s.flush()
    return snap


def _seed_findings(s: Session, orgs: list[int], run_id: int, now: datetime,
                   reviewed_at: datetime) -> dict[str, int]:
    config = load_benchmark_config()
    ids: dict[str, int] = {}
    for n, (peer, area, claim, tags, opt) in enumerate(FACTS):
        markdown = (f"Invented page {n + 1} for the demo.\n\n{claim}\n\n"
                    "This organization does not exist.")
        snap = _page(s, orgs[peer], f"page-{n + 1}", markdown,
                     now - timedelta(days=3 + (n * 7) % 60), run_id)
        full, passed = evidence_text(markdown), opt.get("text_check", True)
        start = full.index(claim)
        span = dict(char_start=start if passed else None,
                    char_end=start + len(claim) if passed else None,
                    match_method="exact" if passed else "not_found", stage_a_passed=passed,
                    match_score=1.0 if passed else 0.0, source_url=snap.source_url)
        ai = opt.get("ai", "supported")
        why = opt.get("why", "The sentence states this directly.")
        f = Finding(
            org_id=orgs[peer], snapshot_id=snap.id, run_id=run_id, category="program",
            claim=claim, excerpt=claim, impl_status=opt.get("status", "implemented"),
            capability_area=area, auto_status=ai, judge_model="demo-judge", judge_rationale=why,
            extraction_model="demo-extractor", prompt_version="demo", claim_hash=f"demo-{n:04d}",
            metrics=opt.get("metrics", []), flags=opt.get("flags", []),
            evidence_state="stale" if opt.get("stale") else "current", assessed_at=reviewed_at,
            **span)
        s.add(f)
        s.flush()
        row = FindingEvidence(finding_id=f.id, snapshot_id=snap.id, excerpt=claim,
                              excerpt_hash=f"demo-{n:04d}", text_version="demo",
                              source_span=claim if passed else None, **span)
        s.add(row)
        s.flush()
        s.add(FindingAssessment(
            finding_id=f.id, evidence_id=row.id, run_id=run_id, model="demo-judge",
            prompt_version="demo", rationale=why, area_fits=True,
            verdict="uncertain" if ai == "needs_review" else ai,
            overstates="judge_overstates" in f.flags,
            status_mismatch="judge_status_mismatch" in f.flags))
        ids[claim] = f.id
        for key, kind in (("duplicate_of", "possible_duplicate"),
                          ("conflicts_with", "metric_conflict")):
            if key in opt:
                s.add(FindingLink(finding_id=ids[opt[key]], other_id=f.id, kind=kind,
                                  detail={"explanations": ["Invented for the demo"]}))
                if kind == "possible_duplicate":
                    f.dup_group, f.dup_kind = ids[opt[key]], "ambiguous"
        if tags is not None:
            note = " | ".join(f"[{t}] {config.tags[t].caveat}" for t in tags)
            record_decision(s, f, "approved", ANALYST, note, reviewed_at, source="demo seed")
        elif claim in REJECTED:
            record_decision(s, f, "rejected", ANALYST, REJECTED[claim], reviewed_at,
                            source="demo seed")
    s.flush()
    return ids


def _seed_runs(s: Session, orgs: list[int], rng: random.Random, now: datetime) -> int:
    plan = [("research", 40, True, "succeeded"), ("research", 39, False, "succeeded"),
            ("extraction", 32, False, "succeeded"), ("verification", 30, False, "partial"),
            ("research", 9, False, "stopped_budget"), ("extraction", 4, True, "succeeded")]
    extraction_id = 0
    for kind, days, dry, status in plan:
        start = now - timedelta(days=days)
        run = ResearchRun(kind=kind, status=status, dry_run=dry, triggered_by="demo", config={},
                          caps={"firecrawl_credits": 60, "openai_usd": 1.0},
                          counts={"organizations": 6}, started_at=start,
                          finished_at=start + timedelta(minutes=rng.randint(2, 18)))
        s.add(run)
        s.flush()
        if kind == "extraction" and not dry:
            extraction_id = run.id
        for n in range(24):
            hit = not dry and n % 5 == 0
            crawl = kind == "research"
            s.add(UsageRecord(
                run_id=run.id, org_id=orgs[n % 6], created_at=start,
                provider="firecrawl" if crawl else "openai",
                operation="scrape" if crawl else kind, dry_run=dry, cache_hit=hit,
                model=None if crawl else "demo-model", succeeded=n != 13,
                credits=(0 if hit else 1) if crawl else None,
                tokens_in=None if crawl else 0 if hit else 900 + n * 11,
                tokens_out=None if crawl else 0 if hit else 200 + n * 7,
                est_cost_usd=0 if crawl or hit else round(0.0015 + n * 0.0001, 6)))
    return extraction_id


def seed(engine: Engine, now: datetime | None = None) -> dict[str, int]:
    """Replaces all content of a demo database."""
    now, rng = now or datetime.now(UTC), random.Random(20)
    config, reviewed_at = load_benchmark_config(), now - timedelta(days=2)
    with session_scope(engine) as s:
        if s.connection().execute(text("SELECT mode FROM app_environment")).scalar() != "demo":
            raise SetupError("not a demo database")
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables
                           if t.name != "app_environment")
        s.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        for role, email in EMAILS.items():
            s.add(UserRole(user_id=DemoSessions.USERS[role], email=email, role=role))
        orgs = _seed_organizations(s, rng, now)
        run_id = _seed_runs(s, orgs, rng, now)
        ids = _seed_findings(s, orgs, run_id, now, reviewed_at)

        playbook = Playbook(
            version="demo-playbook", key_message="Do one small thing at a time.",
            authorship_note="Invented for the demo.", recommendations=_entries(ids),
            profile_mapping=[ProfileMapping(practice="alumni_support", area=ART,
                                            item="Past participant contact")])
        evidence, profile = collect_evidence(s, config), _profile()
        bench = build_benchmark(s, evidence, profile, playbook.profile_mapping, config)
        save_benchmark(s, bench, reviewed_at)
        report = generate(s, playbook, profile, evidence, bench, config, reviewed_at)
        if report.blocked:
            raise SetupError(f"demo recommendations blocked: {report.blocked}")
        recs = current_recommendations(s)
        for rec in recs:  # the engine's wording names its real client; the demo must not
            rec.confidence_reason = rec.confidence_reason.replace("DMVMA", "organization")
        s.flush()
        links = links_for(s, [r.id for r in recs])
        for rec in recs:
            if decision := DECISIONS.get(rec.key):
                record_recommendation_decision(
                    s, rec, recommendation_hash(rec, links[rec.id]), decision, ANALYST, None,
                    reviewed_at, source="demo seed")
        record_decision(s, s.get_one(Finding, ids[WITHDRAWN]), "rejected", ANALYST, "Outdated",
                        now - timedelta(days=1), source="demo seed")
        s.flush()
        counts = {"organizations": len(orgs), "findings": len(ids), "recommendations": len(recs),
                  "approved": sum(r.review_status == "approved" for r in
                                  s.query(Recommendation))}
    with engine.begin() as conn:
        _install_reset(conn)
        close_web_api(conn)
    return counts


# Baseline and reset exist only in databases this seeder has filled.
RESET_FUNCTION = """CREATE OR REPLACE FUNCTION demo_reset(max_age_seconds integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE state public.demo_state%ROWTYPE;
BEGIN
  IF (SELECT mode FROM public.app_environment) IS DISTINCT FROM 'demo' THEN
    RAISE EXCEPTION 'not a demo database';
  END IF;
  SELECT * INTO state FROM public.demo_state FOR UPDATE;
  IF state.last_reset > now() - make_interval(secs => greatest(max_age_seconds, 1)) THEN
    RETURN false;
  END IF;
  DELETE FROM public.recommendation_reviews WHERE id > state.recommendation_review_id;
  DELETE FROM public.finding_reviews WHERE id > state.finding_review_id;
  UPDATE public.findings t SET review_status = b.review_status, reviewed_by = b.reviewed_by,
         reviewed_at = b.reviewed_at, review_note = b.review_note
    FROM public.demo_baseline b WHERE b.kind = 'finding' AND b.id = t.id
     AND (t.review_status, t.reviewed_by, t.reviewed_at, t.review_note)
         IS DISTINCT FROM (b.review_status, b.reviewed_by, b.reviewed_at, b.review_note);
  UPDATE public.recommendations t SET review_status = b.review_status,
         reviewed_by = b.reviewed_by, reviewed_at = b.reviewed_at, review_note = b.review_note
    FROM public.demo_baseline b WHERE b.kind = 'recommendation' AND b.id = t.id
     AND (t.review_status, t.reviewed_by, t.reviewed_at, t.review_note)
         IS DISTINCT FROM (b.review_status, b.reviewed_by, b.reviewed_at, b.review_note);
  UPDATE public.demo_state SET last_reset = now();
  RETURN true;
END $$"""
RESET_STATEMENTS = (
    """DROP TABLE IF EXISTS demo_baseline""",
    """DROP TABLE IF EXISTS demo_state""",
    """CREATE TABLE demo_baseline AS
      SELECT 'finding'::text AS kind, id, review_status, reviewed_by, reviewed_at, review_note
      FROM findings
      UNION ALL
      SELECT 'recommendation', id, review_status, reviewed_by, reviewed_at, review_note
      FROM recommendations""",
    """CREATE TABLE demo_state AS
      SELECT now() AS last_reset,
             (SELECT coalesce(max(id), 0) FROM finding_reviews) AS finding_review_id,
             (SELECT coalesce(max(id), 0) FROM recommendation_reviews)
               AS recommendation_review_id""",
    """ALTER TABLE demo_baseline ENABLE ROW LEVEL SECURITY""",
    """ALTER TABLE demo_state ENABLE ROW LEVEL SECURITY""",
    RESET_FUNCTION,
    "REVOKE ALL ON FUNCTION demo_reset(integer) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION demo_reset(integer) TO dmvma_api",
    # No administrator can exist in a demo database, whatever the API does.
    "REVOKE INSERT, UPDATE, DELETE ON user_roles FROM dmvma_api",
    "ALTER TABLE user_roles DROP CONSTRAINT IF EXISTS demo_has_no_admin",
    "ALTER TABLE user_roles ADD CONSTRAINT demo_has_no_admin CHECK (role <> 'admin')",
)


def _install_reset(conn: Connection) -> None:
    for statement in RESET_STATEMENTS:
        conn.exec_driver_sql(statement)


def prepare(url: str, api_password: str, ca_certificate: str | None = None) -> dict[str, int]:
    """Migrate, mark, seed, and create the restricted login."""
    from alembic import command
    from alembic.config import Config

    engine = create_engine(url, connect_args=tls_arguments(url, ca_certificate),
                           hide_parameters=True)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            if "app_environment" in tables:
                mode = conn.execute(text("SELECT mode FROM app_environment")).scalar()
                if mode == "internal":
                    raise SetupError("this database is marked internal")
            else:
                mode = None
            if mode is None and "organizations" in tables and conn.execute(
                    text("SELECT EXISTS (SELECT 1 FROM organizations)")).scalar():
                raise SetupError("this database already holds data and is not marked as a demo")
        backend = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend / "alembic"))
        with engine.connect() as conn:
            cfg.attributes["connection"] = conn  # the same, verified connection settings
            command.upgrade(cfg, "head")
        with engine.begin() as conn:
            mark_environment(conn, "demo")
            ensure_login(conn, API_LOGIN, api_password, member_of="dmvma_api")
        return seed(engine)
    finally:
        engine.dispose()


def main() -> None:
    url, password = (os.environ.get(n) for n in ("DEMO_OWNER_DATABASE_URL", "DEMO_API_PASSWORD"))
    if not url or not password or len(password) < 16:
        sys.exit("Set DEMO_OWNER_DATABASE_URL and DEMO_API_PASSWORD (16 characters or more). "
                 f"The normal settings in {REPO_ROOT.name}/.env are ignored on purpose.")
    ca_file = os.environ.get("DEMO_DATABASE_CA_FILE")
    try:
        ca = Path(ca_file).read_text("utf-8") if ca_file else None
        print("Demo data ready:", prepare(url, password, ca))
    except (SetupError, OSError) as exc:
        sys.exit(f"Refused: {exc}")


if __name__ == "__main__":
    main()
