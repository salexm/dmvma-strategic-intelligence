# DMVMA Strategic Intelligence Platform

An evidence-grounded competitive intelligence tool for DMV Music Alliance leadership. It
ranks comparable organizations, researches their public websites, extracts structured
findings with source evidence, checks that evidence automatically and by human review,
benchmarks capabilities against DMVMA, and produces reviewed strategic recommendations.

> **Status:** Phases 1–5 built; Phase 6 in progress (API and dashboard are built; deployment is next). The Phase 5 recommendations are drafts awaiting human review:
> - ingestion and explainable ranking;
> - automated web research and a provisional hybrid ranking (the rule-based ranking stays
>   operational);
> - structured extraction with deterministic and AI evidence checks, and human review;
> - qualitative benchmarking and an explainable recommendation engine, using human-approved
>   findings only. The code makes no LLM calls; an AI assistant helped draft the private
>   wording (see [Data handling](#data-handling)). Recommendations stay drafts until a human
>   approves them.
>
> Research data, recommendations and reports are private and never committed. See
> [docs/roadmap.md](docs/roadmap.md).

## How it works

```
Inventory (local) → relevance ranking → website research (Firecrawl) → structured extraction
(OpenAI) → evidence matching + LLM check → human review → benchmarking → recommendations
→ PostgreSQL → API (reading and human review only) → dashboard
```

Research runs only from the command line, under hard budget caps. The dashboard never
triggers paid API calls. Details: [docs/architecture.md](docs/architecture.md).

## Local setup (Windows, Git Bash)

Prerequisites: Python 3.12, Docker Desktop (running); Node 22 or newer for the dashboard.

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

### Web research commands (Phase 3)

```bash
../.venv/Scripts/python -m dmvma_intel.cli research --preset A         # dry run (default)
../.venv/Scripts/python -m dmvma_intel.cli research --preset A --live  # billable, approved runs only
../.venv/Scripts/python -m dmvma_intel.cli research --resume <run_id> --live
../.venv/Scripts/python -m dmvma_intel.cli rank-hybrid                 # local, from stored embeddings
../.venv/Scripts/python -m dmvma_intel.cli run-summary <run_id>
../.venv/Scripts/python -m dmvma_intel.cli apply-corrections        # owner-verified record fixes (private file)
```

`research` is a **dry run unless `--live` is given**: it prints the planned Firecrawl
credits and OpenAI cost per cap, with the safety margin, and records the plan. A live run
is refused if the plan does not fit the caps, if the DMVMA profile is not approved, or if a
key is missing. Presets live in `config/research.toml`.

### Findings pipeline commands (Phase 4)

```bash
../.venv/Scripts/python -m dmvma_intel.cli extract              # dry run: plan + worst-case cost
../.venv/Scripts/python -m dmvma_intel.cli extract --live       # approved runs only
../.venv/Scripts/python -m dmvma_intel.cli assess [--live]      # AI evidence assessment
../.venv/Scripts/python -m dmvma_intel.cli review-export        # private CSV for reviewers
../.venv/Scripts/python -m dmvma_intel.cli review-import FILE   # apply decisions (all-or-nothing)
../.venv/Scripts/python -m dmvma_intel.cli findings-summary
```

Each stored public page is turned into findings in three stages:

1. **Extraction.** A strict-schema model call returns a capability area, a claim, a
   verbatim excerpt, a delivery status (implemented, historical, planned,
   under_development or unknown), and any metrics or dates.
2. **Stage A (deterministic).** The excerpt must be found in the stored text. Numbers in
   the claim, and any stored metrics or dates, must appear in the excerpt. Injection-like
   text is flagged.
3. **Stage B (AI judge).** A different model rates the support. Results are labelled
   "AI-checked", never "verified".

Only human-approved findings, reviewed through the CSV round-trip, can feed benchmarking.

### Benchmark and recommendation commands (Phase 5, offline)

```bash
../.venv/Scripts/python -m dmvma_intel.cli benchmark                 # what approved evidence shows
../.venv/Scripts/python -m dmvma_intel.cli recommend                 # benchmark + recommendations
../.venv/Scripts/python -m dmvma_intel.cli recommend-review-export   # private CSV for the reviewer
../.venv/Scripts/python -m dmvma_intel.cli recommend-review-import FILE
../.venv/Scripts/python -m dmvma_intel.cli strategy-report           # private draft (Markdown + HTML)
../.venv/Scripts/python -m dmvma_intel.cli strategy-report --final   # approved items only
```

- **Benchmark.** For each organization and area it reports what is described as current, how
  broad that is, how much evidence exists and how safely it can be read. No approved evidence
  means "not known", never zero. Organizations are not ranked, and offering a program is never
  treated as proof that it works.
- **Recommendations.** Wording comes from a private playbook and is checked before it is stored:
  every citation must be an eligible approved finding, and amounts, percentages, effectiveness
  claims and uncited organizations are rejected. Priority is computed from four rated criteria
  with reasons. It is a structured judgement, not a probability.
- **Publication.** A recommendation is final only if a human approved exactly that content and
  all its evidence is still approved, unchanged and current.
- **Advice, not decisions.** Approval covers the wording and evidence. Whether to implement
  anything is a separate leadership decision that this system does not record.

### Web API (Phase 6)

The API serves approved evidence to viewers and the review workflow to reviewers. It cannot
start research or call a language model, and it holds no provider keys. Routes:
[docs/openapi.json](docs/openapi.json); design:
[docs/architecture.md](docs/architecture.md#phase-6-web-api-and-access-control).

There are two separate environments, and the API refuses to start if they are mixed up:

| | Internal | Public demo |
|---|---|---|
| Data | Real, on this computer only | Entirely invented (fictional arts organizations) |
| Sign-in | Local Supabase Auth, no public sign-up | One click as a fictional viewer or reviewer |
| Administrator | Yes | Does not exist |
| Reviews | Permanent, under your own name | Reset automatically |

Internal setup, once, **after backing up and migrating the database**:

```bash
../.venv/Scripts/python -m dmvma_intel.local_setup init      # writes secrets to private/local/
docker compose --profile internal up -d --wait               # adds the sign-in server
../.venv/Scripts/python -m dmvma_intel.local_setup add-user EMAIL --role admin
API_ENV_FILE=../private/local/api.env ../.venv/Scripts/python -m dmvma_intel.api
```

Demo data goes only into an empty database, or one already marked as a demo:

```bash
DEMO_OWNER_DATABASE_URL=... DEMO_API_PASSWORD=... ../.venv/Scripts/python -m dmvma_intel.demo_seed
```

### Dashboard (Phase 6)

React and TypeScript. Six pages: overview, organizations, benchmarking, recommendations, and for
reviewers evidence review and research operations.

Try the demo (invented data, two terminals):

```bash
.venv/Scripts/python scripts/demo_local.py     # throwaway database + API; add --reviews to allow decisions
cd frontend && npm install && npm run dev      # http://127.0.0.1:5174
```

Internal dashboard, with the internal API from the previous section running:

```bash
cd frontend && npm run dev:internal            # http://127.0.0.1:5173
```

Checks (from `frontend/`):

```bash
npm run lint && npm run typecheck && npm test  # unit tests, no server needed
npx playwright install chromium                # once
npm run e2e                                    # browser tests; starts the demo by itself
DEMO_READ_ONLY=1 npm run e2e                   # the same with decisions switched off
```

### How research works

1. **robots.txt** is checked before a site is touched (unreachable robots.txt = stay out).
2. **Map** (1 credit) lists the site's URLs; a fresh cached map is reused for free.
3. **Page selection** is a deterministic, explained ranking: home, about/mission,
   programs, impact/annual reports, funding, partners, membership, events. Login, legal,
   translated, PDF, off-site and filter pages are excluded, and each page type is capped for
   diversity. Selecting *k* pages always returns the first *k* of a larger selection, so a
   later, deeper run reuses earlier pages from the cache.
4. **Scrape** (1 credit/page) stores markdown snapshots keyed by content hash. Unchanged
   content only updates `last_seen_at`; changed content adds a version (history kept).
5. **Embeddings** (`text-embedding-3-small`) are computed from public page text only and
   cached by chunk hash, so unchanged text is never paid for twice.
6. **Hybrid ranking** adds the cosine similarity to DMVMA's *public website* as one more
   criterion on top of the frozen rules. It is provisional until human labels exist.

Every request goes through `BudgetGuard` (caps checked before sending), retries are bounded
with exponential backoff and `Retry-After`, at most 2 requests run concurrently, and an
interrupted run resumes from what is already stored without paying twice.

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
- The rule above covers the application. Development was not free of external model exposure:
  an AI coding assistant (Claude Code) was used to build it, and private project inputs,
  including the baseline and profile, were accessed by it. It also drafted the private
  recommendation wording. No further confidential text should be shared with it unless the
  organization authorizes that.

## Repository layout

```
backend/dmvma_intel/   pipeline + API code (flat modules)
backend/alembic/       database migrations
backend/tests/         synthetic-fixture tests
config/settings.toml   budget caps, models, pricing (no secrets)
config/research.toml   page selection, cache TTLs, embeddings, hybrid weights, run presets
config/extraction.toml Phase 4 prompts/schema versions, Stage A rules, judge batching, run caps
config/benchmark.toml  Phase 5 tag rules, practice vocabulary, thresholds, scoring weights
frontend/              dashboard (src/), browser tests (e2e/)
scripts/               local demo launcher
docs/                  architecture, API schema, roadmap, data dictionary
```
