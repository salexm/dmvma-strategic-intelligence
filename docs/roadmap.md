# Roadmap

Target: deployed MVP in about 30–45 development hours. Each phase ends with tests, a
results report, and a stop for review.

| # | Phase | Budget | Status | Live-API approval point |
|---|---|---|---|---|
| 1 | Foundation | 2.5 h | ✅ Done (2026-12-15) | — |
| 2 | Ingestion + Stage-A ranking | 4.5 h | Next | — |
| 3 | Research pipeline + Stage-B ranking | 5.5 h | | A: shortlist validation + embeddings; B: 5-org pilot scrape |
| 4 | Extraction + verification | 6 h | | C: extraction + judge (~$1–2) |
| 5 | Benchmark + recommendations | 5 h | | D: recommendation drafting; internal-context decision |
| 6 | FastAPI read API | 3.5 h | | — |
| 7 | Frontend (4 pages) | 8 h | | — |
| 8 | Security (Supabase Auth, roles, CORS) | 3 h | | — |
| 9 | Deploy (Render + Supabase) | 3 h | | E: data-hosting authorization, repo, deploy |
| M2 | Basic automated monitoring | 6–8 h | After MVP | GitHub secrets + schedule |

**Deferred until after the MVP:** Firecrawl Search discovery, Monitoring and Research
pages, admin review UI, 990 and financial ingestion, append-only verification history,
larger eval sets, mypy in CI, generated API types.

## Phase 1 results (2026-12-15)

- Repo skeleton, settings (`SecretStr`), JSON logging with secret redaction, BudgetGuard,
  client protocols + fakes, external-processing gate, 11-table schema with an initial
  Alembic migration (CHECK/FK/UNIQUE constraints, RLS on every table), local Postgres 17,
  CI workflow (not pushed yet).
- Tests: 38 passed (unit + integration against Docker Postgres); ruff clean.
- Raw data files are unchanged (SHA-256 verified before and after).
- Deviations from plan: `config/settings.toml` instead of YAML (stdlib parser, one fewer
  dependency); pg8000 instead of psycopg (Windows Application Control blocks psycopg's DLL).
