# Roadmap

Target: deployed MVP in about 30–45 development hours. Each phase ends with tests, a
results report, and a stop for review.

| # | Phase | Budget | Status | Live-API approval point |
|---|---|---|---|---|
| 1 | Foundation | 2.5 h | ✅ Done (2026-12-15) | — |
| 2 | Ingestion + Stage-A ranking | 4.5 h | ✅ Done, approved (2026-12-17) | — |
| 3 | Research pipeline + Stage-B ranking | 5.5 h | Next, not started | A: shortlist validation + embeddings; B: 5-org pilot scrape |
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

## Phase 2 results (2026-12-17)

- Ingestion (`ingest.py`, `normalize.py`): header-contract validation, read-only workbook
  access with before/after SHA-256 check, normalization of names/aliases/URLs/geography,
  provenance linking, conflict reporting, duplicate *candidates* for human review, and an
  idempotent Postgres upsert that never overwrites ranking results or manual tiers.
  All evidence rows were linked; a re-run inserts 0 rows.
- Ranking (`ranking.py`, `config/ranking.toml`, version `rules-v2`, frozen before
  labeling): six weighted criteria scored 0–3 or unknown, coverage-aware shrinkage,
  per-criterion explanations, rule-based tiers kept separate from relevance, a TF-IDF
  keyword baseline, a 30-org validation shortlist, and an automatically proposed pilot.
  Leakage guard: prior labels and analyst notes are not features (enforced by a test).
- Evaluation (`evaluation.py`): blind, shuffled 18-org labeling template; precision@5,
  NDCG@10, tier accuracy and macro-F1. Metrics are pending human labels.
- Phase 3 hooks: `semantic_similarity` criterion (weight 0 for now), cosine and
  threshold mapping, hybrid scoring tested with fake embeddings.
- Private outputs (gitignored): draft DMVMA profile, ingest/ranking reports, shortlist,
  label template.
- Tests: 125 passed; ruff clean. CI actions upgraded to `checkout@v7` and
  `setup-python@v7` (Node 24).
- Deviations: stdlib `argparse` instead of Typer, and `openpyxl` without pandas (fewer
  dependencies); the profile is TOML instead of YAML.
- Known limitations: rules were tuned on *unlabeled* outputs before being frozen;
  inventory text is sparse (geography unknown for most rows); benchmark recall depends on
  mission phrasing; the organizational-scale criterion is mostly unknown. Phase 3 web
  text and the labels address these.

### Decisions at Phase 2 sign-off (2026-12-17)

Organization-specific details are kept in `private/HANDOVER.md` and
`private/dmvma_profile.toml`.

- DMVMA's public website is recorded in the profile and on the reference organization row.
- A provisional pilot of 5 organizations (2 core peers, 1 strategic benchmark, 2 capability
  analogs) plus 1 alternate was chosen by the project owner. It is final only after
  Phase 3 validation (website, legal status, current activity).
- Records that reference DMVMA itself are excluded from competitor selection, shortlists,
  pilots and evaluation sampling until clarified. Their records and provenance are kept.
- The DMVMA reference profile is accepted as a draft. Final approval waits for the
  owner's review of the actual file (`approved = false`).
- The 18-organization blind sheet awaits independent human labeling. No labels or
  metrics may be generated.

## Resume checklist (start of next session)

1. `docker compose up -d --wait`, then from `backend/`: tests, ruff, `alembic upgrade head`.
2. Read `private/HANDOVER.md` for the pilot list, open questions and proposed live-run caps.
3. **Still open / needs owner approval:**
   - final profile approval
   - clarification of the DMVMA-related records
   - human labels on the evaluation sheet (needed before ranking metrics or semantic-threshold calibration)
   - verification of model names and prices in `config/settings.toml` against the official pricing pages
   - **explicit approval of live run A, then separately of live run B**
4. Phase 3 build order:
   - Firecrawl client wrapper (map/scrape, timeouts, backoff, ≤2 retries) behind `BudgetGuard`
   - content cache and snapshots
   - rule-based page selector
   - run tracking and usage persistence
   - embeddings of public text only, then hybrid Stage-B ranking
   - dry-run first, then the approved live runs
