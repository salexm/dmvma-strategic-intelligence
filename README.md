# DMVMA Strategic Intelligence Platform

An evidence-grounded competitive intelligence tool for DMV Music Alliance leadership. It
ranks comparable organizations, researches their public websites, extracts structured
findings with source evidence, checks that evidence automatically and by human review,
benchmarks capabilities against DMVMA, and produces reviewed strategic recommendations.

> **Status:** Phases 1–2 complete (foundation, ingestion, explainable ranking). Phase 3
> (website research) has not started. No web research has been run and no findings exist.
> See [docs/roadmap.md](docs/roadmap.md) for the resume checklist and open approvals.

## How it works

```
Inventory (local) → relevance ranking → website research (Firecrawl) → structured extraction
(OpenAI) → evidence matching + LLM check → human review → benchmarking → recommendations
→ PostgreSQL → read-only API → dashboard
```

Research runs only from the command line, under hard budget caps. The dashboard never
triggers paid API calls. Details: [docs/architecture.md](docs/architecture.md).

## Local setup (Windows, Git Bash)

Prerequisites: Python 3.12, Docker Desktop (running), Node 20+ (from Phase 7).

```bash
cp .env.example .env              # then fill in values locally; never commit .env
docker compose up -d --wait       # local Postgres on 127.0.0.1:5433
python -m venv .venv
.venv/Scripts/python -m pip install -e "backend[dev]"
cd backend
../.venv/Scripts/alembic upgrade head
../.venv/Scripts/python -m pytest -q
../.venv/Scripts/ruff check .
```

Integration tests use a separate `dmvma_test` database (created automatically) and are
skipped if Postgres isn't reachable.

## Offline pipeline commands (from `backend/`)

```bash
../.venv/Scripts/python -m dmvma_intel.cli ingest          # inventory → Postgres (idempotent)
../.venv/Scripts/python -m dmvma_intel.cli rank            # scores, tiers, explanations, shortlist
../.venv/Scripts/python -m dmvma_intel.cli eval-template   # blind labeling sheet
../.venv/Scripts/python -m dmvma_intel.cli eval-ranking    # metrics once labels exist
```

None of these commands call an external API. Reports are written to `private/`.

### How ranking works

Each organization is scored 0–3 on mission alignment, audience overlap, geographic
relevance, program overlap, operating model and scale. A criterion with no evidence is
**unknown**, never 0. The ranking score is a weighted mean over the known criteria, pulled
toward a prior when evidence coverage is low. Tiers (core peer, strategic benchmark,
capability analog, potential partner, commercial platform, low relevance) are assigned by
separate, explicit rules. Prior analyst labels are never used as features, so evaluation
against human labels stays honest.

## Data handling

- `data/` holds DMVMA's confidential source files. They are read-only inputs and are
  never committed.
- `private/` holds confidential derived files (profile, labels, review sheets, caches).
  It is never committed.
- By default only public information (organization names, public URLs, public web pages)
  is sent to external services. Internal text needs explicit authorization
  (`ALLOW_INTERNAL_TEXT_TO_OPENAI`).

## Repository layout

```
backend/dmvma_intel/   pipeline + API code (flat modules)
backend/alembic/       database migrations
backend/tests/         synthetic-fixture tests
config/settings.toml   budget caps, models, pricing (no secrets)
docs/                  architecture, roadmap, data dictionary
```
