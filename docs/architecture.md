# Architecture

A modular monolith with one backend package (`dmvma_intel`), one PostgreSQL database, and
a static React frontend. Research execution is kept separate from serving the dashboard.

Shorter introductions: [how the pipeline works](pipeline.md), [security](security.md),
[deployment](deployment.md). This page records the design decisions behind them.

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
  Evidence gate (integrity re-check + enforced Q-tags) → qualitative benchmark
  (state / breadth / coverage / confidence, or unknown) vs local DMVMA profile
                    ▼
  Private playbook → grounding checks → explained priority → human review → publishable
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
| HTTP | `api/` (Phase 6) | Viewers only read; reviewers can also decide; no route triggers research or a model call |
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
- **Curated DMVMA profile file** instead of an LLM extraction step in the pipeline. It was
  drafted with an AI coding assistant during development and approved by the project owner.
- **Scales to 30–50 orgs without re-architecture:** organization-level work units,
  idempotent upserts, resumable runs, bounded thread-pool concurrency, per-org page caps.

## Phase 6: web API and access control

```
browser ─► API (loopback only in internal mode)
             1. token: ES256 signature, issuer, audience, expiry ─► user id, nothing else
             2. route: role from user_roles must reach the route's minimum
             3. database: restricted login + row-level security, role looked up again
```

| Role | Can do |
|---|---|
| Viewer | Read approved findings, benchmarks and published recommendations |
| Reviewer | Also read drafts and research usage, and approve or reject |
| Administrator | Also change or remove other people's access (internal only) |

### Design decisions

- **Two independent layers.** The API's login is only a member of `dmvma_api`. PostgreSQL
  policies receive a user id, never a role, so a bug in one route cannot show a draft to a
  viewer. The limit: code that fully controls the API process could claim any user id.
- **What even an administrator's session cannot do:** edit findings or recommendation text,
  change scores, read raw inventory rows, or alter the review history. The API has no
  privilege for it.
- **Roles are not in the token.** Removing access works on the next request, not at expiry.
- **Reviews carry the signed-in identity.** The user id and email come from the verified token
  and `user_roles`. A request cannot name a reviewer, and the database rejects any other name.
- **Decisions refer to what was read.** Each one carries the content hash and the status the
  reviewer saw. If either has changed, it is refused with 409 instead of overwriting.
- **Hidden means "not found".** Viewers get 404 for drafts, and draft counts are `null`.
- **Same rules as the command line.** CSV import and web review share one function, and
  publication is still decided only by `publishable_recommendations()`.
- **Environments are marked in the database** (`app_environment`). Internal mode accepts only
  loopback addresses. Demo mode refuses to start beside `private/`, `data/` or `.env`, or with
  provider keys set.
- **The demo has no administrator** at any level: no identity, no routes, and a database
  constraint against the role. Visitors share invented data that resets when someone signs in
  after the interval, or on request. Free-text comments are off.
- **The sign-in server has its own database and login.** The API login cannot open it, and the
  API holds only a link to the public keys.

### Dashboard

- **Two builds, not one with a switch.** The demo build contains no internal sign-in code, and the
  internal build refuses any address outside this computer. Each build stops if the API reports
  the other mode.
- **The dashboard decides what to show, the API what is allowed.** Hidden menu items are a
  convenience; every request is checked again.
- **Research status and relevance are separate everywhere.** Status is a badge (not researched, not
  enough evidence yet, reviewed evidence, ...). Relevance is plain text. The benchmark page lists who
  is missing and why, so a gap never looks like a low rating.
- **Unknown is written out**, never drawn as an empty bar or zero.
- **Filters live in the address**, so views can be bookmarked and "Back" works. Unknown values in an
  address are ignored.
- **Types come from `docs/openapi.json`** (`npm run gen:api`), so an API change that breaks the
  dashboard fails the type check.
- **Untrusted text is only ever text.** Raw HTML is banned by lint, only http(s) links are
  clickable, and a content security policy limits where the page can send data.
- **Demo decisions are off by default**, enforced by the API (`API_DEMO_ALLOW_REVIEWS`).
- **Sessions last for one browser tab.** Closing it signs out.
- **Accessibility** is checked with axe (WCAG 2.2 AA rules) on every page, on desktop and phone
  sizes. Automated checks do not replace a test with real users.

### Containers, builds and deployment

| File | Purpose |
|---|---|
| `docker-compose.yml` | Internal: database, sign-in server, and with the profile `internal` the API and dashboard |
| `docker-compose.demo.yml` | Demo: its own project and network, database in memory, no env file and no mounted folder |
| `docker/api.Dockerfile`, `docker/web.Dockerfile` | One API image; one dashboard image per environment |
| `render.yaml` | Demo hosting. Automatic deployment is off. |
| `scripts/check_builds.py` | Searches builds and images for credentials, private files and unexpected addresses |

- **Loopback also inside containers.** The internal API refuses any address but this computer's, and
  a container has its own "this computer". Loosening the rule would have removed a safeguard, so the
  API shares the dashboard container's network, and nginx there forwards the three local ports.
  All ports are published on 127.0.0.1 only.
- **The build context is a list of what may go in,** not of what must stay out. A new private folder
  is left out by default.
- **TLS to a remote database is always verified.** pg8000 would otherwise accept any certificate.
  Only loopback and container-network hosts connect without TLS.
- **Supabase's web roles get nothing.** Supabase grants them rights on new tables and functions by
  default; the demo seed removes those. Tested on the real Supabase PostgreSQL image.
- **The demo seed is run by a person from their own computer.** The hosted API never holds the
  database owner's password.
- **CI needs no secrets.** The read-only demo is tested as containers, decisions with the local
  launcher, so both modes and both ways to start are covered.

## Phase 5: benchmarking and recommendations

Deterministic code that makes no LLM or network calls when it runs. The private wording it uses
was drafted with an external AI assistant (see the first design decision). Service functions take a session and return
Pydantic models or ORM rows, so the Phase 6 API can use them directly.

| Module | Responsibility |
|---|---|
| `evidence.py` | The only door from `approved_findings()` to Phase 5: integrity re-check, tag enforcement, duplicate grouping, amount masking, unrelated-metric removal, reason for every exclusion |
| `benchmark.py` | Organization × capability area assessments, area sufficiency, practice comparison with the DMVMA profile |
| `recommendations.py` | Playbook schema, grounding checks, scoring, versioned persistence, staleness, CSV review, `publishable_recommendations()` |
| `report.py` | Leadership report (Markdown + self-contained HTML) from one list of blocks; roadmap selection |
| `config/benchmark.toml` | Public, generic methodology: tag rules, practice vocabulary, thresholds, weights, banned phrases |

```
approved_findings() ─► collect_evidence ─► build_benchmark ◄── DMVMA profile (private, local)
                             │                   │
   private playbook ─► validate ─► evidence_problems ─► score ─► versioned recommendation
                                                          │ pending
                     publishable_recommendations() ◄── CSV review (append-only history)
```

### Design decisions

- **No LLM at run time.** Eligibility, comparison and scoring must be reproducible, and the
  pipeline may not send DMVMA's confidential baseline to a model. Wording is curated in a
  private playbook, and the code treats that playbook as untrusted input.
- **Development did use an external model.** Claude Code accessed the private baseline and
  profile and drafted the playbook wording, so that text left the machine. The playbook must
  carry an `authorship_note`, which every report prints. Confidential inputs are not to be
  shared with an assistant again unless the organization authorizes it.
- **Advice is separate from decisions.** `review_status` means a reviewer accepts the wording and
  evidence. Implementation decisions belong to leadership and are not stored; reports say so in
  the summary, on every card and in the plan.
- **Tags are rules, not prose.** Each `Q-…` tag has a machine effect (weight, delivery reading,
  amount masking, metric use, scope) and a caveat that is always shown. Notes that cannot be
  parsed exclude the finding.
- **Practices are matched on the approved claim only,** not the wider excerpt, because the
  claim is what the reviewer approved.
- **Four separate readings instead of a score.** State, breadth, coverage and confidence are
  never combined, organizations are never ranked, and unknown is stored as unknown.
- **Corroboration means the same activity.** Two organizations that each support a different
  half of an idea count as limited evidence. Limited evidence caps priority at medium.
- **Priority explains itself.** Four rated criteria with reasons, plus a check whether other
  weights would change the level. It orders a discussion; it is not a probability.
- **Approval covers exact content.** Same inputs change nothing. Different content becomes a
  new pending version, and the old one stays with its history. Publication re-checks the
  approval hash and every citation live, so a stored flag or a direct database edit cannot
  publish anything.
- **Internal text stays out of the repository.** Recommendation wording, the DMVMA mapping and
  reports live in `private/`. Hosting the internal columns needs a data-hosting decision
  before Phase 9.

## Phase 4: extraction and evidence verification

| Module | Responsibility |
|---|---|
| `extraction.py` | Output schema; evidence text (plain text, contact details redacted, versioned); chunking; prompts with untrusted-data delimiters; confidentiality guard; Stage A; deduplicated persistence; stale detection; cached runner |
| `verification.py` | Stage B AI assessment: batches per source, IDs assigned by code, verdict-to-status mapping |
| `consolidation.py` | Near-duplicate groups (reporting phrases ignored for comparison only) and conflicting aggregate metrics with period, population and definition notes. Derived links only; nothing merged |
| `review.py` | Stage C CSV export/import (all-or-nothing, content-hash and edit checks, append-only history); `approved_findings()` gateway for Phase 5 |
| `openai_client.parse` | Responses API, strict JSON-schema Structured Outputs, `store: false`, no tools, typed refusal/truncation/invalid errors that carry billed usage |

```
eligible snapshots (pilot, selected, not excluded, latest) ─► evidence text ─► chunks
   ─► cache hit? ─► confidentiality guard ─► gpt-6.1-terra (strict schema) ─► Stage A
   ─► findings (dedup by claim) + evidence rows ─► Stage B: gpt-6.2-sol on Stage-A-passing
   evidence only ─► auto_status ("AI-checked") ─► review CSV ─► human decision
   ─► approved_findings() ─► Phase 5
```

### Design decisions

- **Identifiers are never model output.** Each request carries one source, so snapshot IDs
  come from code. The judge's item IDs are local labels mapped back by code, and invented
  IDs are ignored.
- **Deterministic before probabilistic.** Stage A checks the following before any judge
  call:
  - the excerpt is in the stored text;
  - every number in the claim appears in the excerpt;
  - every stored metric and date appears in the excerpt;
  - there is no injection-like text.

  Fabricated evidence is never paid for twice and can never become `supported`; a database
  CHECK enforces that independently of the code.
- **A different, stronger judge model.** This reduces correlated errors with the
  extractor. Verdicts are stored per evidence row; the finding takes the best verified
  verdict.
- **Defense in depth against prompt injection:**
  - per-request random delimiters, and delimiter sequences stripped from page text;
  - explicit data-not-instructions rules;
  - no tools, schema-constrained output and `store: false`. That is an API storage
    setting, not a guarantee of zero provider retention, which is why only public text
    is ever sent;
  - Stage A verbatim matching and injection-pattern flags.
- **Bounded worst-case cost.** Reasoning tokens are billed as output, so the estimate uses
  the full `max_output_tokens` allowance. Unusable outputs (refusal, truncation, invalid)
  are charged their actual usage, cached and never retried automatically.
- **Reproducible and versioned.** The cache keys cover text version, prompt version,
  schema version and model. Older extractions and assessments stay. A changed snapshot
  makes its evidence stale instead of silently re-pointing it.
- **Qualifications travel with approvals.** Reviewer caveats (historical, advertised,
  self-reported, currency, no outcomes, count-once) are standard `Q-…` tags in the review
  note. Content is never edited in place. A needed correction (e.g. dropping an unrelated
  stored metric) keeps the finding pending until a correction-history mechanism exists.
- **Human review is the only gate to Phase 5.** The CSV import rejects edited content,
  duplicate or unknown IDs and missing reviewers, and refuses to approve findings that
  failed Stage A or have stale evidence. It also neutralizes spreadsheet formulas in
  scraped text.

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
