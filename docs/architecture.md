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
