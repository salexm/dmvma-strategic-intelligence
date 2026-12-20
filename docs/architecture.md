# Architecture

A modular monolith with one backend package (`dmvma_intel`), one PostgreSQL database, and
a static React frontend. Research execution is kept separate from serving the dashboard.

## Data flow

```
data/*.xlsx ─► ingest (local) ─► organizations
                    │
                    ▼
  Stage A ranking (local only): rule criteria + keyword baseline → shortlist ~30
                    ▼
  Shortlist validation: Firecrawl map + homepage/about scrape (public)
                    ▼
  Stage B ranking: embeddings of public web text vs DMVMA public reference
  → hybrid score + coverage + tier + explanation → approved pilot orgs
                    ▼
  Research: map → rule-based page selector (≤10 pages/org) → markdown snapshots
                    ▼
  Extraction (structured outputs) → deterministic excerpt match → LLM judge
  → findings.auto_status ("AI-checked")
                    ▼
  Human review (CSV round-trip) → findings.review_status ("Human-reviewed")
                    ▼
  Benchmarking (rubric 0–3 / unknown) vs local DMVMA profile
                    ▼
  Recommendations (grounded draft) → grounding validator → human review → published
                    ▼
  PostgreSQL ◄── FastAPI (read-only for viewers; Supabase JWT) ◄── React dashboard
```

## Boundaries

| Concern | Where | Rule |
|---|---|---|
| Billable APIs | `clients.py` protocols + real wrappers | Called only from CLI pipeline steps, always through `BudgetGuard.run` |
| Internal vs public data | `clients.ensure_external_allowed` | Internal text is blocked unless the authorization flag is set |
| Spending | `budget.py` | Caps are checked before each request; reservations are taken under a lock; dry-run makes no calls |
| Persistence | `models.py` + Alembic | Constraints enforce vocabularies; RLS deny-by-default on every table |
| HTTP | `api/` (Phase 6) | Read-only for viewers; no route triggers research |
| Web destinations | `pages.unsafe_reason`, `robots.py` | Public http(s) hosts only; robots.txt respected; access-restricted pages never requested |
| Scraped content | `content_snapshots.markdown` | Untrusted data: stored and rendered as text, never interpreted as instructions |

## Key decisions

- **Postgres everywhere** (Docker locally, a service container in CI, Supabase in
  production) avoids differences between SQL dialects. No pgvector: about 300 vectors fit
  in memory and numpy cosine similarity takes milliseconds.
- **pg8000 driver:** pure Python. The dev machine's Windows Application Control policy
  blocks psycopg's bundled libpq DLL.
- **Protocols + fakes** for Firecrawl and OpenAI. The whole pipeline is testable offline,
  and vendor SDK changes stay inside one module.
- **Hand-curated DMVMA profile** instead of LLM extraction of the baseline. It is
  cheaper, more accurate, and approved once.
- **Scales to 30–50 orgs without re-architecture:** organization-level work units,
  idempotent upserts, resumable runs, bounded thread-pool concurrency, per-org page caps.

## Phase 3: research pipeline

| Module | Responsibility |
|---|---|
| `retry.py` | `ProviderError` classification (retryable / fatal / billed), bounded exponential backoff with jitter, `Retry-After` |
| `firecrawl_client.py` | Firecrawl v2 `map` + `scrape` over httpx, one HTTP request per call, semaphore of 2 |
| `openai_client.py` | `POST /v1/embeddings`; rate-limit 429 (retry) vs quota 429 (fatal) |
| `pages.py` | URL safety (no private IPs, credentials, odd ports, internal hosts), deterministic page selection |
| `robots.py` | robots.txt per origin (RFC 9309, conservative on errors), Crawl-delay |
| `research.py` | Targets, runs, usage records, map/snapshot cache, change detection, concurrent runner, summary |
| `semantic.py` | Preprocessing, chunking, content-addressed embedding cache, pooling, hybrid ranking |

```
research --preset X ─► plan (same runner, dry mode, no network) ─► plan × (1+margin) ≤ caps?
        │ --live, profile approved, keys present
        ▼
 per org (2 workers): robots ─► map (cache | Firecrawl) ─► select pages ─► per page:
   cache hit (fresh snapshot) | robots check ─► scrape ─► classify ─► snapshot (hash)
        ▼
 embeddings (public snapshots only) ─► chunk cache ─► org vector ─► hybrid ranking
        ▼
 usage_records (every attempt, cache hit, plan) ─► run summary (research_runs.counts)
```

### Design decisions

- **One HTTP library, no vendor SDKs.** The SDKs retry internally, so BudgetGuard would
  not see or cap those attempts. With httpx, each call is exactly one request.
  `httpx.MockTransport` tests request/response handling offline, and FastAPI's test client
  needs httpx in Phase 6 anyway.
- **Two safety margins.** BudgetGuard reserves `estimate × 1.15` for each in-flight
  request. Before a live run, the whole dry-run plan × 1.15 must also fit each cap, so a run
  is not stopped half-way and left with biased coverage.
- **Billing-aware failure accounting.** Firecrawl and OpenAI error responses that return
  no document are documented as unbilled and charged 0. Client timeouts are charged the
  estimate, because the provider may have finished the work.
- **Recovery from durable state, not a task table.** Every step is idempotent and
  cache-first. `--resume` re-runs the same targets; completed work comes back as fresh cache
  hits, and the budget is rebuilt from that run's `usage_records`.
- **Postgres is the cache.** Firecrawl's own cache still bills 1 credit per page, so only
  our stored snapshots save credits. Snapshots are keyed by (page, content hash).
  `fetched_at` and `last_seen_at` give version history without duplicate rows.
- **Content-addressed embeddings.** The cache key is (chunk hash, model, preprocessing
  version), so a model or preprocessing change re-embeds automatically and unchanged text
  never does. No pgvector: about 30 organization vectors are compared in pure Python in
  milliseconds. No numpy or tiktoken: a conservative 3-chars-per-token estimate bounds
  cost, and the API reports actual tokens.
- **Comparable similarity.** Every organization is embedded from the same top-2 selected
  pages, with cross-page boilerplate removed, so a site's richness or its navigation menu
  does not drive similarity.
- **Owner-verified corrections with provenance.** A private corrections file records who
  verified what, when, and from which source. `ingest` re-applies it, so a re-ingest can't
  silently revert it, and original values are kept. Automated research never targets
  manual or historical records.
- **Evidence quality is separate from relevance.** Off-site redirects, parked or
  placeholder pages and owner exclusions keep content out of embeddings; the snapshots
  themselves are preserved. Hybrid-v2 reports research coverage and flags next to the score
  and never lowers relevance because evidence is missing: those orgs get a rule-only row.
- **Selection v2.1 learned from live runs.** A page's own last URL segment decides its
  type. Parent-only matches, article slugs, numbered variants and pages below a relevance
  floor are deprioritized or dropped. Owner-verified URLs fill gaps in site maps and are
  requested exactly as verified. A recent 404 is never requested twice.
- **Rules-v2 stays the operational ranking.** The hybrid score is provisional, and every
  row records whether its semantic thresholds are saturated, so a constant semantic boost
  is never mistaken for a ranking signal.
- **Stale evidence is never compared.** An org vector counts only if its text hash matches
  the org's current eligible text. When selected pages change, the old vector is flagged
  `embedding_stale` and the org drops to a rule-only row until an approved re-embedding.
- **Hybrid ranking is additive and versioned.** rules-v2 stays frozen. The hybrid config
  only gives `semantic_similarity` a weight. Unknown similarity lowers coverage instead of
  counting as 0. Results go to `ranking_results` (one row per org and version) beside the
  Stage-A scores, so the two methods can be evaluated against the same labels.
