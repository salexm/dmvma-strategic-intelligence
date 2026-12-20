"""Embeddings of PUBLIC web text and Stage-B hybrid ranking.

Pipeline: stored snapshots (public pages only) → preprocessing (markdown → plain text,
cross-page boilerplate removed) → chunks (≤ ``max_chunk_tokens`` estimated) → embeddings
cached by (chunk hash, model, prep version) → length-weighted mean per organization →
cosine similarity with DMVMA's *public website* vector → ``semantic_similarity`` criterion.

Confidentiality: the only text source is ``content_snapshots`` (scraped public pages), and
every request passes ``ensure_external_allowed(DataOrigin.PUBLIC)``. The private DMVMA
profile, the baseline and inventory notes are never inputs to this module.

Hybrid ranking reuses the frozen rules-v2 scorer with one change: the semantic criterion
gets a positive weight. Unknown similarity (no embedded web text) stays unknown — it lowers
coverage (shrinking toward the prior) instead of counting as 0.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dmvma_intel.budget import OPENAI_CALLS, OPENAI_USD, BudgetGuard, Measured, openai_cost_usd
from dmvma_intel.clients import DataOrigin, Embeddings, OpenAIAPI, ensure_external_allowed
from dmvma_intel.config import AppConfig, EmbeddingConfig, HybridConfig, Settings
from dmvma_intel.db import session_scope
from dmvma_intel.models import (
    ChunkEmbedding,
    ContentSnapshot,
    Organization,
    OrgEmbedding,
    RankingResult,
    SourcePage,
)
from dmvma_intel.ranking import (
    OrgFeatures,
    RankingConfig,
    RuleScorer,
    cosine,
    needs_dmvma_clarification,
)
from dmvma_intel.research import sha256_text
from dmvma_intel.retry import RetryPolicy, call_with_retries

EMBEDDING_SOURCE = "public_web"

# --- Preprocessing and chunking ----------------------------------------------------------------

_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"(https?://|www\.)\S+")
_HTML = re.compile(r"<[^>]+>")
_MARKUP = re.compile(r"[#>*_`|~]+|^\s*[-+]\s+|^\s*\d+\.\s+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def clean_lines(markdown: str) -> list[str]:
    """Markdown → plain-text lines (images and URLs dropped, link text kept)."""
    text = unicodedata.normalize("NFKC", markdown)
    text = _IMAGE.sub(" ", text)
    text = _LINK.sub(r"\1", text)
    text = _HTML.sub(" ", text)
    text = _URL.sub(" ", text)
    lines = []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", _MARKUP.sub(" ", raw)).strip()
        if line:
            lines.append(line)
    return lines


def preprocess_pages(pages: Sequence[str], min_line_words: int) -> list[str]:
    """Clean each page; drop short lines (menus, buttons) and lines repeated on several pages
    of the same site (navigation, footers, newsletter boxes) — they would make every site
    look alike."""
    cleaned = [clean_lines(p) for p in pages]
    seen_on = Counter(line.casefold() for lines in cleaned for line in set(lines))
    out = []
    for lines in cleaned:
        kept: list[str] = []
        local: set[str] = set()
        for line in lines:
            key = line.casefold()
            if len(line.split()) < min_line_words or key in local:
                continue
            if len(cleaned) > 1 and seen_on[key] > 1:
                continue
            local.add(key)
            kept.append(line)
        out.append("\n".join(kept))
    return out


def estimate_tokens(text: str, chars_per_token: float) -> int:
    return max(1, math.ceil(len(text) / chars_per_token))


def chunk_text(text: str, max_tokens: int, chars_per_token: float) -> list[str]:
    """Greedy packing of lines into chunks of ≤ max_tokens (estimated); over-long lines are
    split at sentence, then word boundaries. Deterministic."""
    max_chars = int(max_tokens * chars_per_token)
    pieces: list[str] = []
    for line in text.split("\n"):
        if len(line) <= max_chars:
            pieces.append(line)
            continue
        buf = ""
        for unit in (w for s in _SENTENCE.split(line) for w in _split_words(s, max_chars)):
            if buf and len(buf) + 1 + len(unit) > max_chars:
                pieces.append(buf)
                buf = unit
            else:
                buf = f"{buf} {unit}".strip()
        if buf:
            pieces.append(buf)
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        if not piece.strip():
            continue
        if current and len(current) + 1 + len(piece) > max_chars:
            chunks.append(current)
            current = piece
        else:
            current = f"{current}\n{piece}" if current else piece
    if current:
        chunks.append(current)
    return chunks


def _split_words(sentence: str, max_chars: int) -> list[str]:
    if len(sentence) <= max_chars:
        return [sentence]
    words, parts, buf = sentence.split(), [], ""
    for word in words:
        word = word[:max_chars]
        if buf and len(buf) + 1 + len(word) > max_chars:
            parts.append(buf)
            buf = word
        else:
            buf = f"{buf} {word}".strip()
    return parts + ([buf] if buf else [])


# --- Organization texts ------------------------------------------------------------------------


@dataclass
class OrgText:
    org_id: int
    snapshot_ids: list[int]
    chunks: list[str]

    def chunk_hashes(self, prep_version: str) -> list[str]:
        return [chunk_hash(c, prep_version) for c in self.chunks]


def chunk_hash(text: str, prep_version: str) -> str:
    return sha256_text(f"{prep_version}\n{text}")


def org_texts(session: Session, org_ids: Sequence[int], ecfg: EmbeddingConfig,
              max_chars_per_page: int) -> dict[int, OrgText]:
    """Public page text per org: the latest snapshot of each of the top-ranked selected
    pages (the same page budget for every org keeps similarities comparable).

    Excluded content is never embedded: pages with an ``excluded_reason`` (off-site redirect,
    parked or placeholder page, owner exclusion) and every page of a historical org."""
    out = {}
    historical = set(session.scalars(select(Organization.id).where(
        Organization.id.in_(list(org_ids) or [-1]),
        Organization.operating_status == "historical")))
    for org_id in org_ids:
        if org_id in historical:
            out[org_id] = OrgText(org_id, [], [])
            continue
        pages = session.scalars(
            select(SourcePage).where(SourcePage.org_id == org_id,
                                     SourcePage.selection_rank.is_not(None),
                                     SourcePage.selection_rank <= ecfg.pages_per_org,
                                     SourcePage.excluded_reason.is_(None))
            .order_by(SourcePage.selection_rank)).all()
        snaps = []
        for page in pages:
            snap = session.scalar(
                select(ContentSnapshot).where(ContentSnapshot.page_id == page.id)
                .order_by(ContentSnapshot.last_seen_at.desc(), ContentSnapshot.id.desc())
                .limit(1))
            if snap is not None:
                snaps.append(snap)
        texts = preprocess_pages([s.markdown[:max_chars_per_page] for s in snaps],
                                 ecfg.min_line_words)
        chunks = [c for t in texts for c in chunk_text(t, ecfg.max_chunk_tokens,
                                                       ecfg.chars_per_token)]
        out[org_id] = OrgText(org_id, [s.id for s in snaps], chunks[: ecfg.max_chunks_per_org])
    return out


# --- Embedding with cache ------------------------------------------------------------------------


@dataclass
class EmbedReport:
    orgs_with_text: int = 0
    orgs_without_text: list[int] = field(default_factory=list)
    chunks_total: int = 0
    chunks_cached: int = 0
    chunks_embedded: int = 0
    chunks_planned: int = 0
    requests: int = 0
    est_tokens_planned: int = 0
    org_vectors_new: int = 0

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        unique = self.chunks_cached + self.chunks_embedded + self.chunks_planned
        d["chunk_cache_hit_rate"] = round(self.chunks_cached / unique, 3) if unique else None
        return d


def _batches(items: list[tuple[str, str]], ecfg: EmbeddingConfig) -> list[list[tuple[str, str]]]:
    batches: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    tokens = 0
    for h, text in items:
        t = estimate_tokens(text, ecfg.chars_per_token)
        if current and (len(current) >= ecfg.max_request_inputs
                        or tokens + t > ecfg.max_request_tokens):
            batches.append(current)
            current, tokens = [], 0
        current.append((h, text))
        tokens += t
    if current:
        batches.append(current)
    return batches


def worst_case_tokens(n_orgs: int, ecfg: EmbeddingConfig, max_chars_per_page: int) -> int:
    """Upper bound for orgs whose pages are not scraped yet (used by dry-runs)."""
    per_page = math.ceil(max_chars_per_page / ecfg.chars_per_token)
    per_org = min(ecfg.max_chunks_per_org * ecfg.max_chunk_tokens,
                  ecfg.pages_per_org * per_page)
    return n_orgs * per_org


def embed_orgs(
    engine: Engine,
    openai: OpenAIAPI | None,
    guard: BudgetGuard,
    policy: RetryPolicy,
    settings: Settings,
    app: AppConfig,
    ecfg: EmbeddingConfig,
    org_ids: Sequence[int],
    *,
    run_id: int | None = None,
    unscraped_orgs: int = 0,
) -> EmbedReport:
    model = app.models.embedding
    report = EmbedReport()
    with session_scope(engine) as s:
        texts = org_texts(s, org_ids, ecfg, app.models.max_input_chars_per_page)
        wanted: dict[str, str] = {}
        for t in texts.values():
            if not t.chunks:
                report.orgs_without_text.append(t.org_id)
                continue
            report.orgs_with_text += 1
            for h, c in zip(t.chunk_hashes(ecfg.prep_version), t.chunks, strict=True):
                wanted.setdefault(h, c)
        report.chunks_total = len(wanted)
        cached = set(s.scalars(select(ChunkEmbedding.chunk_hash).where(
            ChunkEmbedding.model == model, ChunkEmbedding.prep_version == ecfg.prep_version,
            ChunkEmbedding.chunk_hash.in_(list(wanted) or [""]))))
    report.chunks_cached = len(cached)
    missing = [(h, c) for h, c in wanted.items() if h not in cached]

    def send(batch_texts: list[str], est_tokens: int, label: str) -> Embeddings | None:
        # Every text here comes from scraped public pages; the gate is checked per request.
        ensure_external_allowed(DataOrigin.PUBLIC, settings)
        return call_with_retries(
            guard, policy, provider="openai", operation="embed", model=model,
            estimate={OPENAI_USD: openai_cost_usd(app.pricing, model, est_tokens, 0),
                      OPENAI_CALLS: 1.0},
            fn=lambda: openai.embed(batch_texts, model),  # type: ignore[union-attr]
            measure=lambda r: Measured(
                {OPENAI_USD: openai_cost_usd(app.pricing, model, r.tokens_in, 0),
                 OPENAI_CALLS: 1.0}, tokens_in=r.tokens_in),
            context={"target": label})

    if openai is None and not guard.dry_run:
        raise ValueError("a live embedding run needs an OpenAI client")
    for batch in _batches(missing, ecfg):
        est = sum(estimate_tokens(c, ecfg.chars_per_token) for _, c in batch)
        result = send([c for _, c in batch], est, f"{len(batch)} chunks")
        if result is None:  # dry run
            report.chunks_planned += len(batch)
            report.est_tokens_planned += est
            report.requests += 1
            continue
        report.requests += 1
        report.chunks_embedded += len(batch)
        dims = len(result.vectors[0])
        rows = [{"chunk_hash": h, "model": model, "prep_version": ecfg.prep_version, "dims": dims,
                 "vector": v, "est_tokens": estimate_tokens(c, ecfg.chars_per_token),
                 "run_id": run_id} for (h, c), v in zip(batch, result.vectors, strict=True)]
        with session_scope(engine) as s:
            s.execute(insert(ChunkEmbedding).values(rows).on_conflict_do_nothing())

    if guard.dry_run and unscraped_orgs:
        est = worst_case_tokens(unscraped_orgs, ecfg, app.models.max_input_chars_per_page)
        remaining = est
        while remaining > 0:  # one planned request per max_request_tokens
            part = min(remaining, ecfg.max_request_tokens)
            guard.run(provider="openai", operation="embed", model=model,
                      estimate={OPENAI_USD: openai_cost_usd(app.pricing, model, part, 0),
                                OPENAI_CALLS: 1.0},
                      fn=lambda: None, context={"target": "worst case for unscraped pages"})
            report.requests += 1
            report.est_tokens_planned += part
            remaining -= part

    if not guard.dry_run:
        report.org_vectors_new = _store_org_vectors(engine, texts, model, ecfg)
    return report


def mean_pool(vectors: Sequence[Sequence[float]], weights: Sequence[float]) -> list[float]:
    """Weighted mean of chunk vectors, L2-normalized (longer chunks carry more weight)."""
    if not vectors:
        raise ValueError("no vectors to pool")
    dims = len(vectors[0])
    if any(len(v) != dims for v in vectors):
        raise ValueError("vectors must share one dimension")
    total = sum(weights) or 1.0
    pooled = [sum(w * v[i] for v, w in zip(vectors, weights, strict=True)) / total
              for i in range(dims)]
    norm = math.sqrt(sum(x * x for x in pooled))
    if norm == 0:
        raise ValueError("pooled vector has zero length")
    return [x / norm for x in pooled]


def _store_org_vectors(engine: Engine, texts: dict[int, OrgText], model: str,
                       ecfg: EmbeddingConfig) -> int:
    new = 0
    with session_scope(engine) as s:
        for t in texts.values():
            if not t.chunks:
                continue
            hashes = t.chunk_hashes(ecfg.prep_version)
            rows = {r.chunk_hash: r for r in s.scalars(select(ChunkEmbedding).where(
                ChunkEmbedding.model == model, ChunkEmbedding.prep_version == ecfg.prep_version,
                ChunkEmbedding.chunk_hash.in_(hashes)))}
            if len(rows) < len(set(hashes)):
                continue  # some chunks failed to embed: leave the org without a new vector
            vector = mean_pool([rows[h].vector for h in hashes],
                               [rows[h].est_tokens for h in hashes])
            text_hash = org_text_hash(hashes, model, ecfg.prep_version)
            stmt = insert(OrgEmbedding).values(
                org_id=t.org_id, source=EMBEDDING_SOURCE, model=model, text_hash=text_hash,
                dims=len(vector), vector=vector, snapshot_ids=t.snapshot_ids,
                chunk_count=len(hashes), prep_version=ecfg.prep_version,
            ).on_conflict_do_nothing().returning(OrgEmbedding.id)
            new += s.execute(stmt).scalar_one_or_none() is not None
    return new


def org_text_hash(chunk_hashes: Sequence[str], model: str, prep_version: str) -> str:
    """Identity of an org vector: exactly which chunks (in order), model and preprocessing."""
    return sha256_text(f"{prep_version}|{model}|" + "|".join(chunk_hashes))


def current_vectors(session: Session, texts: dict[int, OrgText], model: str,
                    prep_version: str) -> dict[int, list[float]]:
    """Org vectors that match each org's CURRENT eligible text. A vector built from content
    that has since been excluded or replaced is not returned (stale evidence)."""
    wanted = {t.org_id: org_text_hash(t.chunk_hashes(prep_version), model, prep_version)
              for t in texts.values() if t.chunks}
    rows = session.execute(select(OrgEmbedding.org_id, OrgEmbedding.text_hash,
                                  OrgEmbedding.vector)
                           .where(OrgEmbedding.model == model,
                                  OrgEmbedding.source == EMBEDDING_SOURCE,
                                  OrgEmbedding.org_id.in_(list(wanted) or [-1]))).all()
    return {org_id: list(vector) for org_id, text_hash, vector in rows
            if wanted.get(org_id) == text_hash}


def latest_vectors(session: Session, model: str, org_ids: Sequence[int]) -> dict[int, list[float]]:
    rows = session.execute(
        select(OrgEmbedding.org_id, OrgEmbedding.vector)
        .where(OrgEmbedding.model == model, OrgEmbedding.source == EMBEDDING_SOURCE,
               OrgEmbedding.org_id.in_(list(org_ids) or [-1]))
        .order_by(OrgEmbedding.org_id, OrgEmbedding.created_at.desc(), OrgEmbedding.id.desc())
    ).all()
    out: dict[int, list[float]] = {}
    for org_id, vector in rows:
        out.setdefault(org_id, list(vector))
    return out


# --- Stage-B hybrid ranking --------------------------------------------------------------------


class MissingReference(RuntimeError):
    """DMVMA's public website has no current embedding, so similarity cannot be computed."""


def hybrid_config(rank_cfg: RankingConfig, hcfg: HybridConfig) -> RankingConfig:
    cfg = rank_cfg.model_copy(deep=True)
    cfg.weights["semantic_similarity"] = hcfg.semantic_weight
    cfg.semantic.cosine_thresholds = hcfg.cosine_thresholds
    cfg.version = hcfg.version
    return cfg


def _research_evidence(session: Session, org: Organization,
                       ecfg: EmbeddingConfig) -> tuple[float, list[str]]:
    """(research coverage 0-1, flags). Coverage = usable selected pages / page budget. This
    describes how much evidence we hold — it is reported, never folded into relevance."""
    flags: list[str] = []
    if org.research_mode == "manual":
        flags.append("manual_research")
    if org.operating_status in ("historical", "unverified"):
        flags.append(f"operating_status_{org.operating_status}")
    flags += sorted((org.validation or {}).get("research_flags") or {})
    pages = session.scalars(select(SourcePage).where(
        SourcePage.org_id == org.id, SourcePage.selection_rank.is_not(None),
        SourcePage.selection_rank <= ecfg.pages_per_org)).all()
    usable = 0
    for page in pages:
        has_snapshot = session.scalar(select(ContentSnapshot.id).where(
            ContentSnapshot.page_id == page.id).limit(1)) is not None
        if page.excluded_reason:
            flags.append("excluded:" + page.excluded_reason.split(":")[0].strip())
        elif has_snapshot:
            usable += 1
    if not pages:
        flags.append("no_pages_researched")
    return round(min(1.0, usable / ecfg.pages_per_org), 3), sorted(set(flags))


def hybrid_rank(engine: Engine, rank_cfg: RankingConfig, hcfg: HybridConfig, model: str,
                org_ids: Sequence[int], ecfg: EmbeddingConfig,
                max_chars_per_page: int) -> list[dict[str, Any]]:
    """Stage-B ranking, persisted to ``ranking_results`` under ``hcfg.version``.

    - ``hybrid`` rows: rules-v2 criteria + semantic similarity (provisional weight and
      thresholds) for orgs whose CURRENT public text has an embedding.
    - ``rule_only`` rows: no comparable semantic evidence (no usable pages, excluded or
      historical content). ``score`` is NULL and the unchanged rules-v2 score is reported in
      ``rule_score`` — missing evidence never lowers relevance and is never ranked as if it
      were a hybrid score.
    Research coverage and flags are stored separately. Earlier versions' rows are kept.
    """
    cfg = hybrid_config(rank_cfg, hcfg)
    scorer = RuleScorer(cfg)
    results = []
    rows: list[dict[str, Any]] = []
    with session_scope(engine) as s:
        ref = s.scalar(select(Organization).where(Organization.is_reference.is_(True)))
        if ref is None:
            raise MissingReference("No DMVMA reference organization")
        ref_text = org_texts(s, [ref.id], ecfg, max_chars_per_page)
        ref_vec = current_vectors(s, ref_text, model, ecfg.prep_version).get(ref.id)
        if ref_vec is None:
            raise MissingReference("DMVMA's current public pages have no embedding; run the "
                                   "research/embedding step first")
        orgs = s.scalars(select(Organization).where(Organization.id.in_(list(org_ids) or [-1]),
                                                    Organization.is_reference.is_(False))).all()
        texts = org_texts(s, [o.id for o in orgs], ecfg, max_chars_per_page)
        vectors = current_vectors(s, texts, model, ecfg.prep_version)
        # Orgs that HAVE an embedding, but of older text: stale until re-embedded.
        embedded = set(s.scalars(select(OrgEmbedding.org_id).where(
            OrgEmbedding.model == model, OrgEmbedding.source == EMBEDDING_SOURCE,
            OrgEmbedding.org_id.in_([o.id for o in orgs] or [-1]))))
        for org in orgs:
            coverage, flags = _research_evidence(s, org, ecfg)
            vec = vectors.get(org.id)
            stale = (vec is None and org.id in embedded and bool(texts[org.id].chunks)
                     and org.operating_status != "historical")
            if stale:
                flags = sorted({*flags, "embedding_stale"})
            cos = cosine(vec, ref_vec) if vec is not None else None
            base = {"stage_a": {"version": org.ranking_version, "score": org.relevance_score,
                                "tier": org.tier},
                    "research": {"coverage": coverage, "flags": flags},
                    "provisional": True}
            if cos is not None:
                a = scorer.assess(OrgFeatures.from_org(org), cos)
                if org.tier_source == "manual":
                    a.tier, a.tier_reason = org.tier, "Manual override"
                elif needs_dmvma_clarification(org.data_conflicts):
                    a.tier, a.tier_reason = None, "Excluded pending clarification"
                method, score, tier = "hybrid", round(a.ranking_score, 4), a.tier
                raw = None if a.raw_score is None else round(a.raw_score, 4)
                crit, crit_cov = a.criterion_json(), round(a.coverage, 4)
                explanation = a.explanation(cfg.version) | base | {
                    "method": "hybrid",
                    "semantic": {"cosine": round(cos, 4),
                                 "score": a.criteria["semantic_similarity"].score,
                                 "thresholds": list(hcfg.cosine_thresholds),
                                 "weight": hcfg.semantic_weight}}
            else:
                why = ("historical organization: content not used" if
                       org.operating_status == "historical" else
                       "STALE embedding: the org's current public text changed after it was "
                       "embedded; excluded from hybrid comparison until an approved refresh"
                       if stale else
                       "no usable public web text embedded" if coverage == 0 else
                       "current public text not embedded yet")
                method, score, tier, raw = "rule_only", None, org.tier, None
                crit, crit_cov = dict(org.criterion_scores or {}), org.relevance_coverage or 0.0
                explanation = base | {"method": "rule_only", "semantic": {
                    "cosine": None, "note": f"Semantic similarity unavailable ({why}); "
                    "shown with its rule-based score only. Not comparable with hybrid scores."}}
            values = {"org_id": org.id, "version": cfg.version, "method": method,
                      "score": score, "rule_score": org.relevance_score, "raw_score": raw,
                      "coverage": crit_cov,
                      "semantic_cosine": None if cos is None else round(cos, 6),
                      "research_coverage": coverage, "research_flags": flags, "tier": tier,
                      "criterion_scores": crit, "explanation": explanation}
            rows.append(values)
            results.append({"org_id": org.id, "name": org.canonical_name, "method": method,
                            "score": score, "rule_score": org.relevance_score,
                            "semantic_cosine": values["semantic_cosine"], "tier": tier,
                            "research_coverage": coverage, "flags": flags,
                            "stage_a_score": org.relevance_score})
        # Saturation: if every hybrid row gets the same semantic score, the semantic criterion
        # adds a constant and cannot reorder anything. Flag it instead of tuning thresholds.
        sem_scores = {v["criterion_scores"]["semantic_similarity"]["score"]
                      for v in rows if v["method"] == "hybrid"}
        saturated = len(sem_scores) <= 1
        for values in rows:
            values["explanation"] = values["explanation"] | {
                "operational_ranking": "rules-v2 (primary until independent evaluation)",
                "thresholds_saturated": saturated}
            stmt = insert(RankingResult).values(values)
            s.execute(stmt.on_conflict_do_update(
                index_elements=[RankingResult.org_id, RankingResult.version],
                set_={k: stmt.excluded[k] for k in values if k not in ("org_id", "version")}
                | {"computed_at": stmt.excluded.computed_at}))
        for r in results:
            r["thresholds_saturated"] = saturated
    # Hybrid rows first (by hybrid score); rule-only rows after, by their own rule score.
    results.sort(key=lambda r: (r["method"] != "hybrid",
                                -(r["score"] if r["method"] == "hybrid" else
                                  (r["rule_score"] or 0)), r["name"]))
    return results
