# DMVMA Strategic Intelligence Platform

An evidence-grounded competitive intelligence tool for DMV Music Alliance leadership. It
ranks comparable organizations, researches their public websites, extracts structured
findings with source evidence, checks that evidence automatically and by human review,
benchmarks capabilities against DMVMA, and produces reviewed strategic recommendations.

> **Status:** Phase 1 (Foundation) complete. No research has been run yet and no real
> findings exist. See [docs/roadmap.md](docs/roadmap.md).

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
