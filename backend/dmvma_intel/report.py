"""Phase 5 leadership report (private preview): Markdown and self-contained HTML.

One list of simple blocks is rendered to both formats, so they always say the same thing.
Written for nontechnical readers. All text is escaped: claims come from scraped pages.
``final=True`` includes only ``publishable_recommendations()``; otherwise every page is marked
as a draft. Approval covers the advice only: no implementation decision is stored or implied.
The report is confidential and belongs under ``private/``.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from dmvma_intel.benchmark import AREA_LABELS, Benchmark
from dmvma_intel.config import BenchmarkConfig
from dmvma_intel.evidence import EvidenceSet
from dmvma_intel.models import CAPABILITY_AREAS, ContentSnapshot, Recommendation
from dmvma_intel.recommendations import (
    PASSIVE_ACTIONS,
    Playbook,
    current_recommendations,
    links_for,
    publishable_recommendations,
    shown_reason,
)

STATE_LABELS = {"observed": "Current", "described": "Mentioned; delivery unclear",
                "historical": "Past activity only", "unknown": "Not known"}
MATURITY_LABELS = {"single_practice": "one practice", "multiple_practices": "several practices"}
STATUS_LABELS = {"implemented": "In place", "historical": "Done in the past",
                 "under_development": "In development", "planned": "Planned",
                 "unverified": "Not confirmed", "not_documented": "Not documented"}
READING_LABELS = {
    "insufficient_evidence": "Not enough evidence to compare",
    "no_current_example": "Only past or unclear examples",
    "already_in_place": "DMVMA already does this",
    "started_or_unproven": "DMVMA has past, planned or unconfirmed work here",
    "potential_opportunity": "Possible opportunity"}
ACTION_LABELS = {"adopt": "Adopt", "pilot": "Pilot (small test)", "partner": "Partner",
                 "monitor": "Wait and monitor", "avoid": "Avoid"}
CRITERIA = {"alignment": "Fit with DMVMA's needs", "evidence": "Strength of evidence",
            "feasibility": "Feasibility", "resources": "Lightness of effort"}
REVIEW_LABELS = {"pending": "Awaiting human review", "approved": "Approved as advice",
                 "rejected": "Rejected"}
NO_DECISION = "Not recorded in this report"


class Citation(BaseModel):
    finding_id: int
    org_name: str
    statement: str
    caveats: list[str]
    url: str | None
    seen_on: str


@dataclass(frozen=True)
class Roadmap:
    active: list[Recommendation]
    next_up: list[Recommendation]
    waiting: list[Recommendation]


def plan_roadmap(recs: Sequence[Recommendation], cfg: BenchmarkConfig) -> Roadmap:
    """Limited starts, in priority order, with a per-area limit so one team is not overloaded.
    Rejected and stale recommendations are never scheduled."""
    active: list[Recommendation] = []
    next_up: list[Recommendation] = []
    waiting: list[Recommendation] = []
    for rec in recs:
        if rec.review_status == "rejected" or rec.evidence_state == "stale":
            continue
        if rec.action in PASSIVE_ACTIONS:
            waiting.append(rec)
        elif (len(active) < cfg.roadmap.max_active
              and sum(r.category == rec.category for r in active) < cfg.roadmap.max_per_area):
            active.append(rec)
        else:
            next_up.append(rec)
    return Roadmap(active, next_up, waiting)


def build_citations(session: Session, evidence: EvidenceSet, ids: set[int]) -> list[Citation]:
    items = [i for i in evidence.items if i.id in ids]
    snapshots = {s.id: s for s in session.scalars(select(ContentSnapshot).where(
        ContentSnapshot.id.in_({i.finding.snapshot_id for i in items})))}
    return [Citation(finding_id=i.id, org_name=i.org_name, statement=i.statement,
                     caveats=list(i.caveats), url=i.finding.source_url,
                     seen_on=f"{snapshots[i.finding.snapshot_id].last_seen_at:%Y-%m-%d}")
            for i in sorted(items, key=lambda i: i.id)]


# --- Blocks -----------------------------------------------------------------------------------

Block = tuple[str, Any]


_PROFILE_REF = re.compile(r"\s*\((?:[^()]*§[^()]*|scope note)\)")


def plain_text(text: str) -> str:
    """Drop internal document references such as "(§7)" that mean nothing to readers."""
    return _PROFILE_REF.sub("", text)


def _dmvma_cell(bench: Benchmark, area: str) -> str:
    items = next(d for d in bench.dmvma if d.area == area).items
    counts: dict[str, int] = {}
    for item in items:
        label = STATUS_LABELS[item["status"]].lower()
        counts[label] = counts.get(label, 0) + 1
    return "; ".join(f"{n} {label}" for label, n in counts.items())


def _cell_text(cell: Any) -> str:
    if cell.state == "unknown":
        return "Not known"
    text = STATE_LABELS[cell.state]
    if cell.maturity:
        text += f", {MATURITY_LABELS[cell.maturity]}"
    return f"{text} (evidence: {cell.coverage}; confidence: {cell.confidence})"


def _numbered(texts: Sequence[str]) -> str:
    return texts[0] if len(texts) == 1 else ", ".join(texts[:-1]) + " and " + texts[-1]


def _card(rec: Recommendation, orgs: list[str]) -> list[Block]:
    detail = rec.priority_detail
    blocks: list[Block] = [
        ("card", rec.title),
        ("facts", [("Area", AREA_LABELS[rec.category]), ("Suggested action",
                                                         ACTION_LABELS[rec.action]),
                   ("Priority", rec.priority.capitalize()),
                   ("Confidence", rec.confidence.capitalize()),
                   ("Peer evidence", rec.evidence_strength.capitalize()),
                   ("Effort", rec.effort.capitalize()),
                   ("Benchmark organizations", ", ".join(orgs)),
                   ("Review of this advice", REVIEW_LABELS[rec.review_status]
                    + (" - EVIDENCE OUT OF DATE" if rec.evidence_state == "stale" else "")),
                   ("Leadership decision to go ahead", NO_DECISION)]),
    ]
    if rec.evidence_state == "stale":
        blocks += [("h4", "Why this is out of date"), ("ul", rec.stale_reasons)]
    blocks += [
        ("p", rec.summary),
        ("h4", "Why it matters for DMVMA"), ("p", rec.relevance_to_dmvma),
        ("ul", [f"{plain_text(n['text'])} "
                f"({STATUS_LABELS.get(n['status'], n['status']).lower()})"
                for n in rec.dmvma_needs]),
        ("h4", "What DMVMA already has"), ("p", rec.dmvma_overlap_note),
        ("h4", "What it might bring (hypotheses to test, not promises)"),
        ("ul", rec.benefit_hypotheses),
        ("h4", "How it could be done"),
        ("table", (["When", "Step"],
                   [[f"By day {s['phase']}", s["text"]] for s in rec.steps])),
        ("p", f"Timeline: {rec.timeline}"),
        ("h4", "People and resources"), ("p", rec.resources),
        ("h4", "What it depends on"), ("ul", rec.dependencies),
        ("h4", "Risks"), ("ul", rec.risks),
        ("h4", "How to tell whether it is working"), ("ul", rec.kpis),
        ("h4", "What we do not know"), ("ul", rec.evidence_limitations),
        ("h4", "Why this priority and confidence"),
        ("table", (["Question", "Rating (0-3)", "Weight", "Reason"],
                   [[label, str(detail["ratings"][k]["rating"]),
                     f"{detail['ratings'][k]['weight'] * 100:.0f} of 100",
                     shown_reason(detail["ratings"][k]["reason"])]
                    for k, label in CRITERIA.items()])),
        ("p", f"Weighted rating {detail['score']:.2f} of 3, which gives {rec.priority} priority."
              + (f" Held at {rec.priority} because of {_numbered(detail['caps'])}."
                 if detail["caps"] else "")
              + (" The level stays the same when the weights are changed." if detail["stable"]
                 else " This level is sensitive: with other weights it would be "
                      f"{_numbered(detail['other_bands'])}.")
              + f" Confidence: {rec.confidence_reason}"),
        ("endcard", None),
    ]
    return blocks


def build_blocks(session: Session, bench: Benchmark, evidence: EvidenceSet,
                 playbook: Playbook, cfg: BenchmarkConfig, generated_at: datetime,
                 *, final: bool = False) -> list[Block]:
    recs = (publishable_recommendations(session, evidence) if final
            else [r for r in current_recommendations(session) if r.review_status != "rejected"])
    if final and not recs:
        raise ValueError("no recommendation is approved with current evidence; nothing to "
                         "publish as final")
    links = links_for(session, [r.id for r in recs])
    names = {i.id: i.org_name for i in evidence.items}
    orgs = {r.id: list(dict.fromkeys(names[link.finding_id] for link in links[r.id]
                                     if link.finding_id in names)) for r in recs}
    road = plan_roadmap(recs, cfg)
    peers = list(dict.fromkeys(c.org_name for c in bench.cells))
    ready = [a for a in bench.areas if a.sufficient]
    gaps = [a for a in bench.areas if not a.sufficient]
    high = [r for r in recs if r.priority == "high"]
    used, distinct = len(evidence.items), len({i.unit for i in evidence.items})
    waiting = sum(c.unreviewed_findings for c in bench.cells)

    blocks: list[Block] = [("h1", "DMVMA strategic opportunities")]
    blocks.append(("notice", "FINAL ADVICE - a human reviewer approved every recommendation "
                             "here as advice. That is not a decision to carry it out. "
                             "Confidential." if final else
                   "DRAFT FOR REVIEW - nothing here is approved yet. Confidential: do not "
                   "forward or publish."))
    blocks.append(("p", f"Prepared {generated_at:%B %d, %Y} for DMV Music Alliance leadership."))

    blocks += [
        ("h2", "1. Executive summary"),
        ("p", f"We compared DMVMA's own documented position with what {len(peers)} music "
              f"organizations say publicly about their work. It uses {used} findings that a "
              f"person reviewed and approved ({distinct} distinct findings, since repeats "
              "count once). It shows what others offer, not how well it works."),
        ("p", f"The evidence supports {len(recs)} suggestions in {len(ready)} areas: "
              f"{'; '.join(a.label.lower() for a in ready)}."),
    ]
    if high:
        blocks += [("h3", "Highest priorities"),
                   ("ul", [f"{r.title}. {r.summary}" for r in high])]
    blocks += [
        ("h3", "The main message"),
        ("p", f"{playbook.key_message} The proposed plan would start at most "
              f"{cfg.roadmap.max_active} activities in the first 90 days."),
        ("h3", "Advice, not decisions"),
        ("p", "Everything here is a recommendation. A reviewer can approve the wording and "
              "evidence of a recommendation, but only DMVMA leadership can decide to carry it out, "
              "with an owner, a budget and a start date. This report records no such decision."),
        ("h3", "What this report cannot tell you"),
        ("ul", ["Whether any peer program is successful. No approved source shows results that "
                "were independently checked.",
                "How DMVMA performs against others in numbers. No comparable figures exist, so "
                "none are shown.",
                "Anything firm about "
                + "; ".join(a.label.lower() for a in gaps) + ". Too little is known so far."]),

        ("h2", "2. How the organizations compare"),
        ("p", "\"Not known\" means we have no approved evidence. It does not mean the "
              "organization does nothing in that area. \"Several practices\" describes how many "
              "things are offered, not how good they are."),
        ("table", (["Area", "DMVMA (own records)", *peers],
                   [[AREA_LABELS[a], _dmvma_cell(bench, a)]
                    + [_cell_text(next(c for c in bench.cells
                                       if c.area == a and c.org_name == p)) for p in peers]
                    for a in CAPABILITY_AREAS])),
        ("p", "Evidence describes how much approved information we have (limited, moderate or "
              "good). Confidence describes how safely it can be read; it is never high, because "
              "all sources are the organizations' own websites."),
        ("h3", "DMVMA's documented constraints"),
        ("ul", [plain_text(c) for c in bench.constraints]),

        ("h2", "3. Opportunities in priority order"),
        ("table", (["#", "Recommendation", "Area", "Action", "Priority", "Confidence", "Effort",
                    "Review of advice"],
                   [[str(n), r.title, AREA_LABELS[r.category], ACTION_LABELS[r.action],
                     r.priority.capitalize(), r.confidence.capitalize(), r.effort.capitalize(),
                     REVIEW_LABELS[r.review_status]
                     + (" (evidence out of date)" if r.evidence_state == "stale" else "")]
                    for n, r in enumerate(recs, 1)])),
        ("p", "Priority combines four ratings: fit with DMVMA's needs, strength of evidence, "
              "feasibility and lightness of effort. It is a structured judgement to help order "
              "the discussion, not a probability or a forecast. Ideas backed by limited evidence "
              "cannot be rated high."),

        ("h2", "4. Recommendation cards"),
    ]
    for rec in recs:
        blocks += _card(rec, orgs[rec.id])

    blocks += [("h2", "5. Proposed 30/60/90-day plan"),
               ("p", "This is a proposal for discussion. Nothing in it has been agreed or "
                     "scheduled. Day 0 would be the day leadership approves an activity and names "
                     "its owner. If no owner is available, do not start that activity."),
               ("table", (["Activity", "By day 30", "By day 60", "By day 90"],
                          [[r.title, *(" ".join(s["text"] for s in r.steps if s["phase"] == p)
                                       or "-" for p in ("30", "60", "90"))]
                           for r in road.active]))]
    if road.next_up:
        blocks += [("h3", "Next, when capacity is available"),
                   ("ul", [r.title for r in road.next_up])]
    if road.waiting:
        blocks += [("h3", "Wait and review later"),
                   ("ul", [f"{r.title}. {r.timeline}" for r in road.waiting])]

    blocks += [
        ("h2", "6. Research gaps and limits"),
        ("h3", "Areas where we know too little"),
        ("ul", [f"{a.label}: {a.reason}." for a in gaps]),
        ("h3", "Limits of this report"),
        ("ul", [f"{waiting} collected findings have not been reviewed and were not used. "
                "Reviewing more of them could change this picture.",
                "All information comes from the organizations' own websites, as they were on the "
                "dates shown in the source list.",
                "Money amounts are hidden where the source does not state a currency.",
                "Some peers work under different national rules for funding, tax and health "
                "insurance.",
                "Funding agreements and sponsorships from past years do not show current "
                "funding.",
                playbook.authorship_note]),
    ]
    if playbook.considered:
        blocks += [("h3", "Considered, but not recommended"),
                   ("ul", [f"{c.title}: {c.reason}" for c in playbook.considered])]

    shown = {link.finding_id for ls in links.values() for link in ls} \
        | {i for p in bench.practices for i in p.finding_ids} \
        | {i for c in playbook.considered for i in c.findings}
    blocks += [
        ("h2", "7. Detail: practices seen at peers, and where DMVMA stands"),
        ("table", (["Area", "Practice", "Described as current by", "Past or unclear", "DMVMA",
                    "Reading", "Sources"],
                   [[AREA_LABELS[p.area], p.label, ", ".join(p.current_peers) or "-",
                     ", ".join(p.other_peers) or "-", STATUS_LABELS[p.dmvma_status],
                     READING_LABELS[p.reading], " ".join(f"[#{i}]" for i in p.finding_ids)]
                    for p in bench.practices])),
        ("p", "\"Possible opportunity\" only means that a peer describes it and DMVMA's records "
              "do not. It is a prompt for discussion, not advice to copy."),
    ]
    blocks += [("h2", "8. Sources"),
               ("p", "Each number refers to one approved finding. \"Note\" lists the limits the "
                     "reviewer attached to it."),
               ("sources", build_citations(session, evidence, shown))]
    return blocks


# --- Renderers ----------------------------------------------------------------------------------

_CITE = re.compile(r"\[#(\d+)\]")
_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>|])")


def safe_url(url: str | None) -> str | None:
    return url if url and re.match(r"https?://[^\s()<>\"']+$", url) else None


def _md(text: str) -> str:
    text = _MD_SPECIAL.sub(r"\\\1", " ".join(str(text).split()))
    return re.sub(r"\\\[#(\d+)\\\]", r"\\[\1\\]", text)


def render_markdown(blocks: Sequence[Block]) -> str:
    out: list[str] = []
    for kind, value in blocks:
        if kind in ("h1", "h2", "h3", "h4"):
            out.append(f"{'#' * int(kind[1])} {_md(value)}")
        elif kind == "card":
            out.append(f"### {_md(value)}")
        elif kind == "endcard":
            out.append("---")
        elif kind == "notice":
            out.append(f"> **{_md(value)}**")
        elif kind == "p":
            out.append(_md(value))
        elif kind == "ul":
            out.append("\n".join(f"- {_md(v)}" for v in value))
        elif kind == "facts":
            out.append("\n".join(f"- **{_md(k)}:** {_md(v)}" for k, v in value))
        elif kind == "table":
            head, rows = value
            out.append("\n".join(["| " + " | ".join(map(_md, head)) + " |",
                                  "|" + "---|" * len(head),
                                  *("| " + " | ".join(map(_md, r)) + " |" for r in rows)]))
        elif kind == "sources":
            rows = [f"| {c.finding_id} | {_md(c.org_name)} | {_md(c.statement)} | "
                    f"{_md(' '.join(c.caveats)) or '-'} | "
                    + (f"[page]({c.url})" if safe_url(c.url) else "-") + f" | {c.seen_on} |"
                    for c in value]
            out.append("\n".join(["| No. | Organization | What it says | Note | Source | Seen |",
                                  "|---|---|---|---|---|---|", *rows]))
    return "\n\n".join(out) + "\n"


def _h(text: str) -> str:
    return _CITE.sub(r'<a class="c" href="#s\1">[\1]</a>', html.escape(str(text)))


_CSS = """
:root{--ink:#1c2430;--muted:#566173;--line:#d9dee7;--soft:#f5f7fa;--accent:#1f4e79}
*{box-sizing:border-box}
body{font:16px/1.55 "Segoe UI",system-ui,sans-serif;color:var(--ink);background:#fff;
max-width:1080px;margin:0 auto;padding:32px 24px 80px}
h1{font-size:2rem;margin:0 0 12px}h2{font-size:1.45rem;margin:48px 0 12px;padding-top:16px;
border-top:2px solid var(--accent)}h3{font-size:1.15rem;margin:28px 0 8px}
h4{font-size:1rem;margin:18px 0 4px}p{margin:8px 0;max-width:78ch}ul{margin:6px 0;padding-left:22px}
li{margin:4px 0;max-width:78ch}
.notice{background:#fff6e0;border:1px solid #e3c36a;padding:12px 16px;
font-weight:600}.scroll{overflow-x:auto;margin:12px 0}
table{border-collapse:collapse;width:100%;font-size:.88rem}
th,td{border:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top;
min-width:84px}
th{background:var(--soft)}td.unknown{color:var(--muted);font-style:italic}
.card{border:1px solid var(--line);padding:18px 22px;margin:22px 0}
.card h3{margin-top:0;font-size:1.25rem;color:var(--accent)}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px 18px;
background:var(--soft);padding:12px 14px;margin:10px 0}dt{font-size:.78rem;color:var(--muted)}
dd{margin:0;font-weight:600}a{color:var(--accent)}a.c{text-decoration:none;font-size:.85em}
@media print{body{max-width:none;padding:0;font-size:11pt}h2{break-before:page}h2:first-of-type{
break-before:auto}.scroll{overflow:visible}table{font-size:8pt}th,td{min-width:0}tr{break-inside:avoid}}
"""


def _html_table(head: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    def cell(value: str) -> str:
        css = ' class="unknown"' if value == "Not known" else ""
        return f"<td{css}>{_h(value)}</td>"
    return ('<div class="scroll"><table><thead><tr>'
            + "".join(f'<th scope="col">{_h(h)}</th>' for h in head) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(map(cell, r)) + "</tr>" for r in rows)
            + "</tbody></table></div>")


def render_html(blocks: Sequence[Block]) -> str:
    title = next(v for k, v in blocks if k == "h1")
    out = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1">'
           '<meta name="robots" content="noindex">'
           f"<title>{html.escape(title)}</title><style>{_CSS}</style></head><body>"]
    for kind, value in blocks:
        if kind in ("h1", "h2", "h3", "h4"):
            out.append(f"<{kind}>{_h(value)}</{kind}>")
        elif kind == "card":
            out.append(f'<section class="card"><h3>{_h(value)}</h3>')
        elif kind == "endcard":
            out.append("</section>")
        elif kind == "notice":
            out.append(f'<p class="notice">{_h(value)}</p>')
        elif kind == "p":
            out.append(f"<p>{_h(value)}</p>")
        elif kind == "ul":
            out.append("<ul>" + "".join(f"<li>{_h(v)}</li>" for v in value) + "</ul>")
        elif kind == "facts":
            out.append("<dl>" + "".join(f"<div><dt>{_h(k)}</dt><dd>{_h(v)}</dd></div>"
                                        for k, v in value) + "</dl>")
        elif kind == "table":
            out.append(_html_table(*value))
        elif kind == "sources":
            rows = "".join(
                f'<tr id="s{c.finding_id}"><td>{c.finding_id}</td><td>{html.escape(c.org_name)}'
                f"</td><td>{html.escape(c.statement)}</td>"
                f"<td>{html.escape(' '.join(c.caveats)) or '-'}</td><td>"
                + (f'<a href="{html.escape(c.url or "")}" rel="noopener noreferrer">page</a>'
                   if safe_url(c.url) else "-") + f"</td><td>{c.seen_on}</td></tr>"
                for c in value)
            head = "".join(f'<th scope="col">{h}</th>' for h in (
                "No.", "Organization", "What it says", "Note", "Source", "Seen on"))
            out.append(f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
                       f"<tbody>{rows}</tbody></table></div>")
    out.append("</body></html>\n")
    return "\n".join(out)
