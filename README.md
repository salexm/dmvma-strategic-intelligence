# DMVMA Strategic Intelligence Platform

A competitive intelligence tool for the leadership of DMV Music Alliance (DMVMA), a nonprofit. It
finds comparable organizations, reads their public websites, turns what they say into checked
findings, and derives strategic recommendations. Every recommendation links back to the sentence
on the web page it rests on, and nothing is published before a person has approved it.

![Overview page of the demo](docs/images/overview-viewer.png)

*All screenshots show the public demo. Every organization, finding, number and recommendation in
it is invented.*

> **Status: complete (December 2026).** All parts are built and tested, and the project owner has
> checked every page with the real data. The real research results are private, stay on one
> computer and are not in this repository. The recommendations made from them are drafts until a
> person approves them. The public demo is ready to deploy but not deployed yet.

## What it does

| | |
|---|---|
| **Finds comparable organizations** | Explainable scoring on six criteria. Missing information counts as unknown, never as zero. |
| **Reads public websites carefully** | Respects robots.txt, picks at most 10 useful pages per organization, stores what it read, and stops at fixed spending limits. |
| **Extracts findings with evidence** | Each claim keeps its exact quote, source page and date. |
| **Checks them three times** | Exact text match by code, then a second AI model, then a person. Only the person's approval counts. |
| **Benchmarks without ranking** | Shows what organizations say they do, topic by topic, and where nothing is known. |
| **Recommends with reasons** | Priority comes from four rated criteria that are shown. Withdraw a source, and the recommendation is no longer published. |
| **Works for nontechnical readers** | Plain language, tables behind every chart, keyboard and phone support, WCAG 2.2 AA rules checked automatically. |

| Benchmarking | Recommendation | Evidence review |
|---|---|---|
| ![Matrix of organizations and topics](docs/images/benchmark-matrix.png) | ![Recommendation with reasons and first steps](docs/images/recommendation.png) | ![A finding next to its source text](docs/images/review-finding.png) |

## Architecture

```mermaid
flowchart LR
  subgraph cli["Pipeline: command line only, fixed spending limits"]
    direction TB
    A[Rank organizations] --> B[Read public pages<br/>Firecrawl]
    B --> C[Extract findings<br/>OpenAI]
    C --> D[Check quotes by code,<br/>then a second model]
    E[Benchmark and<br/>recommend, no AI calls]
  end
  DB[(PostgreSQL<br/>row-level security)]
  API[FastAPI<br/>read and review only]
  WEB[React dashboard]
  P((Reviewer))
  D --> DB
  DB -- approved findings only --> E
  E -- drafts --> DB
  DB <--> API <--> WEB
  P -- approves or rejects --> WEB
```

- **The dashboard can never spend money.** Only the command line can call paid services.
- **Two separate environments.** The internal one holds real data and accepts connections from
  its own computer only. The public demo holds invented data and has no administrator.
- **Access is checked twice**, by the API and again by the database.

| Read more | |
|---|---|
| [How the pipeline works](docs/pipeline.md) | Research, evidence checks, recommendation engine, commands |
| [Security](docs/security.md) | Access control, data separation, what protects what, remaining risks |
| [Deployment](docs/deployment.md) | Public demo on Render and Supabase |
| [Guide for leadership](docs/leadership-guide.md) | Using the dashboard, without technical terms |
| [Architecture](docs/architecture.md) · [Data dictionary](docs/data_dictionary.md) · [API schema](docs/openapi.json) · [Roadmap](docs/roadmap.md) | Design decisions, tables, routes, history |

## Technology

| Part | Used |
|---|---|
| Pipeline and API | Python 3.12, FastAPI, Pydantic, SQLAlchemy, Alembic, httpx |
| Database and sign-in | PostgreSQL 17 with row-level security; Supabase Auth, run locally |
| AI and web reading | OpenAI (structured outputs, embeddings), Firecrawl |
| Dashboard | React, TypeScript, Vite, Tailwind CSS, TanStack Query, Recharts |
| Quality | pytest, Vitest, Playwright, axe, Ruff, ESLint, gitleaks, GitHub Actions |
| Hosting | Docker locally; Render and Supabase free plans for the demo |

## Try the demo

You need [Docker](https://www.docker.com/products/docker-desktop/). Nothing else, and no account.

```bash
docker compose -f docker-compose.demo.yml up --build --wait
```

Open <http://127.0.0.1:5174>. Switch between "Viewer" and "Reviewer" at the top right. Decisions are
switched off, as in the public demo. To try them, put `DEMO_ALLOW_REVIEWS=true` in front of the
command. Stop with `docker compose -f docker-compose.demo.yml down`; the data is thrown away.

## Set up for development

You need Python 3.12, Node 22.12 or newer, and Docker. The commands are for Git Bash on Windows; on
Linux and macOS use `.venv/bin/` instead of `.venv/Scripts/`.

```bash
cp .env.example .env                       # fill in locally, never commit
docker compose up -d --wait                # database on 127.0.0.1:5433
python -m venv .venv
.venv/Scripts/python -m pip install -c backend/constraints.txt -e "backend[dev]"
(cd backend && ../.venv/Scripts/alembic upgrade head)
(cd frontend && npm ci)
```

The demo with automatic reload, in two terminals:

```bash
.venv/Scripts/python scripts/demo_local.py # throwaway database + API; --reviews allows decisions
cd frontend && npm run dev                 # http://127.0.0.1:5174
```

### Tests

```bash
cd backend  && ../.venv/Scripts/python -m pytest -q && ../.venv/Scripts/ruff check . ../scripts
cd frontend && npm run lint && npm run typecheck && npm test
npx playwright install chromium            # once
npm run e2e                                # browser tests; starts the demo by itself
```

- Tests use invented data and fake providers. They never call a paid service.
- Database tests create their own `dmvma_test` database and are skipped if PostgreSQL isn't
  running. PostgreSQL roles are shared by a whole server, so point `TEST_DATABASE_URL` at a
  throwaway server if yours also holds real data.
- `python scripts/check_builds.py frontend/dist/demo` checks that a production build holds no
  credentials, private files or unexpected addresses. It also checks container images.
- GitHub Actions runs all of this on every push, plus migrations on an empty database, browser
  tests against the containers, and a secret scan of the whole history.

## Run the internal application

For DMVMA only. It needs the private research database, and it works on that computer only.

Once, **after backing up and migrating the database** (from `backend/`):

```bash
../.venv/Scripts/python -m dmvma_intel.local_setup init     # writes secrets to private/local/
docker compose up -d --wait db auth                         # database and sign-in server
../.venv/Scripts/python -m dmvma_intel.local_setup add-user EMAIL --role admin
```

The last command asks for the password without showing it. Roles are `viewer`, `reviewer` and
`admin`. For a forgotten password, use `set-password EMAIL` the same way. Then, each time:

```bash
docker compose --profile internal up -d --build --wait      # http://127.0.0.1:5173
docker compose --profile internal stop                      # stops it, keeps all data
```

Never add `-v` to `docker compose down` here: it would delete the research database.

For work on the code, the API and dashboard also run without containers:

```bash
API_ENV_FILE=../private/local/api.env ../.venv/Scripts/python -m dmvma_intel.api   # in backend/
npm run dev:internal                                                               # in frontend/
```

## Data handling

- `data/` (confidential source files) and `private/` (everything derived from them) are never
  committed, never copied into a container image, and never read by the demo.
- The application sends only public information to outside services: organization names, public
  addresses and public web pages. Internal text needs explicit authorization
  (`ALLOW_INTERNAL_TEXT_TO_OPENAI`).
- That rule covers the application. Development was not free of external model exposure: an AI
  coding assistant (Claude Code) was used to build it, and it accessed private project inputs,
  including the baseline and profile. It also drafted the private recommendation wording. No
  further confidential text should be shared with it unless the organization authorizes that.

## Known limitations

- **Evidence is what organizations say about themselves.** Nothing shows that a program works, so
  confidence is never high.
- **The research is a sample:** five organizations studied in depth, up to 10 pages each, no PDF
  files. Four of the eight topics have too little evidence to compare.
- **The relevance ranking has not been measured.** That needs labels from an independent person.
  The comparison by text similarity adds nothing yet and is not used for the ranking.
- **Feasibility and effort ratings are one person's judgement**, shown with their reasons.
- **Internal use is limited to one computer.** Colleagues cannot sign in from theirs.
- **Accounts are managed on the command line or through the API.** The dashboard has no page for it.
- **Accessibility was checked by software only,** not with people who use assistive technology.
- **The free demo sleeps** when nobody uses it. The first visit takes about a minute.

## Possible next steps

1. An independent person labels the prepared sample, so the ranking can be measured.
2. More findings reviewed in the four thin topics; PDF annual reports read.
3. A correction workflow for findings that are right but carry a wrong detail.
4. Scheduled checks for changed web pages, inside the same spending limits.
5. A page for managing accounts, and a hosting decision if several people need access.
6. Usability sessions with DMVMA leadership.

## Repository layout

```
backend/dmvma_intel/   pipeline and API          backend/alembic/   database migrations
backend/tests/         tests, invented data      config/            limits, models, rules (no secrets)
frontend/src/, e2e/    dashboard, browser tests  docker/            images and web server settings
scripts/               local demo, build check   docs/              documentation
docker-compose.yml     internal environment      docker-compose.demo.yml, render.yaml   demo
```
