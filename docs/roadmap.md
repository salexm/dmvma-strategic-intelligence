# Roadmap

Target: deployed MVP in about 30–45 development hours. Each phase ends with tests, a
results report, and a stop for review.

| # | Phase | Budget | Status | Live-API approval point |
|---|---|---|---|---|
| 1 | Foundation | 2.5 h | ✅ Done (2026-12-15) | — |
| 2 | Ingestion + Stage-A ranking | 4.5 h | ✅ Done, approved (2026-12-17) | — |
| 3 | Research pipeline + Stage-B ranking | 5.5 h | ✅ Done, approved (2026-12-20) | A, correction run, B: executed |
| 4 | Extraction + verification | 6 h | Next, not started; models must be replaced first (see Phase 4 handover) | C: extraction + judge (re-estimate after model choice) |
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

## Phase 3 results (2026-12-20)

- **Built:**
  - Firecrawl v2 map/scrape and OpenAI embeddings clients over httpx: one request per
    call, timeouts, billing-aware error classification.
  - Bounded retries with exponential backoff and `Retry-After`; every attempt goes through
    BudgetGuard; concurrency is capped at 2.
  - robots.txt policy and URL safety checks.
  - Deterministic, explained, prefix-stable page selection (≤10 pages per org).
  - Postgres cache for maps and page snapshots: TTL, `--refresh`, change detection,
    history kept.
  - Run tracking and per-attempt usage records; recovery via `--resume`.
  - Content-addressed embedding cache and pooled org vectors from public pages only.
  - Provisional Stage-B hybrid ranking stored in `ranking_results`.
  - `research` command: dry-run by default, with live-run gates (plan fits caps with
    margin, profile approved, keys set).
- **Schema:** migration `3b6b1244a740`.
  - New tables: `site_maps`, `chunk_embeddings`, `ranking_results`.
  - New columns on `source_pages`, `content_snapshots`, `org_embeddings`, `usage_records`.
  - New flag `organizations.is_shortlisted`.
  - RLS enabled on every new table.
- **Dependencies:** `httpx` only.
- **Tests:** 223 passed (97 new); ruff clean. Every external call is faked.
- **Dry runs:**
  - Run A: 93 credits planned (31 maps + 62 pages), 106.95 with the 15% margin, against a
    100 cap → does not fit. Embeddings: ≤396,800 tokens, ≤$0.0079 (≤$0.0091 with margin),
    2 calls → fits.
  - Run B: 55 credits planned, 63.25 with margin, against a 60 cap → does not fit when run
    alone. After run A (within the 30-day TTL), the cached maps and first 2 pages leave
    40 credits (46 with margin) → fits.
- **Verified 2026-12-20 (official docs):**
  - Firecrawl: scrape 1 credit/page, map 1 credit/call; Firecrawl's own cached results
    still cost 1 credit; blocked pages and no-document errors cost 0; parsed PDFs cost +1
    credit per PDF page (parsing disabled).
  - OpenAI: `text-embedding-3-small` costs $0.02/1M tokens. `gpt-5` and `gpt-5-mini` were
    shut down on 2026-12-11 and must be replaced before Phase 4.
- **No live request has been made.**

### Phase 3 approvals (2026-12-20)

- Run A Firecrawl cap raised to 110 credits (93 planned × 1.15 = 106.95 fits). The OpenAI
  cap stays at $0.10 and 5 calls.
- Run B cap stays at 60 credits; run B runs after run A to reuse cached pages.
- `max_orgs_per_validation_run = 31` approved.
- 15% margin, concurrency of 2, retry limits, 30-day cache window and the provisional 0.25
  semantic weight are kept.
- Public robots.txt checks are allowed during approved live runs.
- Still pending: profile approval, confirmation of the Firecrawl balance and API-account
  authorization, and explicit go-ahead for run A.

### Live run A results (2026-12-20; organization-level details are private)

- **Run:** 31 organizations (30 shortlisted + DMVMA), 5 minutes, status `partial`. No cap
  was reached and there was no fatal error.
- **Firecrawl:** 79 credits, recorded per request. The provider-reported balance also fell
  by exactly 79 (read via the free `/v2/team/credit-usage` endpoint before and after).
  - 28 maps and 51 pages succeeded.
  - 12 failed attempts cost 0 credits; all were `SCRAPE_ALL_ENGINES_FAILED` on 4 URLs.
- **OpenAI:** 1 embeddings call, **33,445 tokens as reported by the provider**. The
  pre-run estimate was 54,597 tokens (1.6× conservative). Cost is **$0.00067**, computed
  from the list price; the API does not return cost.
- **Coverage:**
  - 26 of 31 sites have text and an embedding (25 competitors + DMVMA).
  - 3 sites were skipped by the robots.txt policy: one robots.txt returned 403, one domain
    no longer resolves, one site cut off the TLS connection.
  - 2 sites returned only a parked-domain style `/lander` page.
- **Semantic signal:** cosine to DMVMA ranges 0.45–0.78 (median 0.56). The placeholder
  thresholds [0.30, 0.40, 0.50] **saturate**: 20 orgs score 3 and 5 score 2, so the
  criterion barely discriminates.
  - Spearman correlation, Stage-A rank vs. cosine: −0.14. Stage-A vs. hybrid: 0.65.
- **Hybrid ranking:** most rank changes come from (a) almost every org gaining a semantic
  score of 3, and (b) orgs that couldn't be researched losing coverage and shrinking toward
  the prior. That is a research failure, not evidence of lower relevance. Tiers did not
  change.
- **Problems found (fixes proposed, not applied):**
  - The page selector matched type words inside long article slugs (3 of 27 second pages
    were articles).
  - `map_limit = 500` truncated a large site; Firecrawl's default is 5,000 for the same
    1 credit.
  - `SCRAPE_ALL_ENGINES_FAILED` was retried although the failure is deterministic.
  - Python's certificate bundle rejected the dev machine's antivirus HTTPS inspection, so
    TLS now verifies against the OS trust store (`truststore`); verification stays on.
- **Updated run B dry-run:** 28 credits planned (32.2 with margin) against a 60 cap → fits.

### Corrections after run A (2026-12-20)

- **Owner-verified record corrections** (private file, applied with provenance, re-applied
  after every ingest):
  - one corrected website; the original URL is kept in `website_history`;
  - one record set to unverified operating status and moved to manual research;
  - one record marked historical, with a successor record identified;
  - two more records moved to manual research (blocked or unresolvable sites);
  - two records whose stored pages don't represent the organization: pages excluded and
    moved to manual research;
  - an owner-verified About URL for DMVMA's reference text;
  - a pilot swap: the alternate was promoted, so no alternate is left.
- **Pipeline research-v2:**
  - Selector: type words count only as a whole URL segment or inside a short slug;
    news/blog/Q&A parent folders mean news; article-like slugs are penalized; `/lander` is
    excluded.
  - Owner-verified candidate URLs; `map_limit` raised to 5000.
  - The map cache is keyed by site root and request limit, so a truncated map is re-mapped.
  - `SCRAPE_ALL_ENGINES_FAILED` is no longer retried.
  - Detection of parked domains, off-site redirects, placeholder pages and
    possibly-historical content. Excluded content is kept but never embedded.
- **Hybrid-v2** (`hybrid-v2-provisional`; v1 rows are kept):
  - Rule-only rows: hybrid score NULL, rules-v2 score unchanged.
  - Research coverage and flags are stored separately from relevance.
  - Vectors must match each org's current eligible text.
- **Correction run (run 8):** 4 sites (3 competitors + DMVMA).
  - **7 Firecrawl credits, provider-reported** (balance delta equals the per-request
    records).
  - OpenAI: 1 call, 4,694 provider-reported tokens, $0.000094 at list price.
  - Chunk cache reuse 85% (82 of 96 chunks).
  - One About URL returned 404.
- **Finding:** with the corrected reference, all 23 orgs with semantic evidence have cosine
  ≥ 0.50, so the provisional thresholds give every one of them a semantic score of 3 and the
  hybrid order equals the rules order.
  - The cosine itself is the only informative semantic output (stable: Spearman 0.91
    between v1 and v2).
  - Calibration waits for independent labels; low or high correlation is not evidence of
    accuracy without ground truth.
- **Tests:** 246 passed (22 new regression tests); ruff clean.
- **Run B dry-run (new pilot):** 41 credits planned (47.15 with margin) against a 60 cap →
  fits.

### Run B and Phase 3 close-out (2026-12-20)

- **More verified sources recorded** with provenance and verification dates:
  - About and program URLs for two orgs.
  - Corrected sites for two orgs. One is now historical: its program's cooperative
    agreement ended on 2025-05-31.
  - A supplementary benchmark org (the historical org's successor). It keeps its
    classification and is not in the pilot.
  - Paid research on non-pilot orgs is deferred.
- **Selector research-v2.1:**
  - A page's own last segment decides its type; a type known only from a parent folder is
    penalized.
  - Numbered variants (`x-2`) and `page-N` are collapsed or excluded.
  - Relevance floor `min_score = 45`; new artist-support terms.
  - Owner-verified URLs are requested exactly as given (trailing slash kept).
  - A recent 404 is never requested again.
  - Owner exclusions are scoped by domain.
- **Semantic ranking:** saturation is flagged on every hybrid-v2 row
  (`thresholds_saturated`), and **rules-v2 is the primary operational ranking** until
  independent evaluation. Thresholds and weights are unchanged and provisional, with no
  tuning without labels; raw cosines and all ranking versions are kept.
- **Run B (run 11):** 5 pilot orgs, 1 map + up to 10 relevant pages each, no OpenAI.
  - **41 Firecrawl credits, provider-reported** (balance delta equals the per-request
    records).
  - Plan was 41 (47.15 with margin) against a 60 cap. All 5 maps and 9 pages came from the
    cache (hit rate 0.255), which saved 14 credits compared with an uncached run.
  - 47 of 50 selected pages are usable (about 279k characters, all English).
  - 3 failures: two 404s listed in a site's own sitemap, one target HTTP 500.
- **Phase 3 totals (live):**
  - Firecrawl: 127 credits (79 + 7 + 41), provider-reported.
  - OpenAI: 38,139 provider-reported tokens, about $0.00076 at list price.
- **Sufficiency for Phase 4:** good for mission, programs, artist support, membership and
  funding mechanisms. Thin for measurable impact (annual reports are PDFs, which are not
  parsed) and for partnerships (one org has a dedicated page). Extraction must record those
  as unknown, not 0.
- **Stale embedding:** one pilot org's selected pages changed in run B after it was
  embedded. Its stored vector is flagged `embedding_stale`, and it is excluded from hybrid
  comparison (rule-only row) until an approved refresh.
- **Tests:** 256 passed; ruff clean. Phase 3 approved by the owner on 2026-12-20.

### Known limitations carried into Phase 4

- **Ranking:** semantic thresholds saturate, so the hybrid score adds no ranking signal;
  rules-v2 is the operational ranking.
- **Evidence:** impact and partnerships evidence is thin; annual reports are PDFs, which
  are not parsed.
- **Coverage:** at most 10 pages per org (a sample, not the whole site). Several non-pilot
  orgs need manual research, or have verified URLs that have not been researched yet.
- **Deferred to future approved runs:** embedding refresh, PDF extraction, further
  scraping, and the remaining manual research. No paid request is pending.

## Phase 4 handover (extraction + verification) — not started

**Goal:** turn the stored pilot snapshots into source-backed findings. Each finding is a
claim plus a verbatim excerpt, automatically checked and then human-reviewed, so that
Phase 5 benchmarking and recommendations rest only on approved evidence.

1. **Approvals before any paid request (approval point C).**
   - Choose the extraction and judge models: the configured `gpt-5` and `gpt-5-mini` were
     shut down on 2026-12-11. The deprecations page lists `gpt-6.2-sol` and
     `gpt-6.1-terra` as replacements.
   - Re-verify model availability, structured-output support and prices on the official
     pages, and update `config/settings.toml` (`[models]` and `[pricing]`).
   - Dry-run the cost from stored snapshot sizes, set a cap (planning figure was ≤ $5),
     and get explicit approval for that specific run.
2. **Input.** Only stored `content_snapshots` of the 5 pilot orgs; no new scraping.
   - Exclude pages with an `excluded_reason`.
   - Scraped text is untrusted data: delimit it in the prompt, expose no tools, ignore
     instructions inside it, and render it as plain text.
   - Only public text may be sent: `ensure_external_allowed(PUBLIC)`. The DMVMA profile and
     baseline never go to the model unless written authorization exists.
3. **Extraction.**
   - One structured-output call per page (or per chunk for long pages) with a Pydantic
     schema: `category`, `claim`, `impl_status` (implemented / historical /
     under_development / planned / unverified), `excerpt` (verbatim), `publication_date`
     (or null), `is_inferred`, `uncertainty`.
   - Versioned prompt (`prompt_version`); every call goes through BudgetGuard.
   - Idempotency: `claim_hash` is unique per org; cache by (snapshot hash, model, prompt
     version), so reruns re-extract nothing.
4. **Verification (AI-checked, never "verified").**
   - First a deterministic check: the excerpt must be found in the snapshot (normalized,
     fuzzy) and `char_start`/`char_end` and `match_score` are recorded.
   - Then an LLM judge sets `auto_status` (supported / partial / unsupported /
     contradicted / needs_review).
   - A finding whose excerpt can't be located is never `supported`.
5. **Human review.** CSV round-trip into `review_status`. Only approved findings feed
   Phase 5.
6. **Missing data.**
   - No evidence for a capability means unknown (NULL), never 0.
   - Coverage and evidence quality are reported separately from scores.
   - Absence of a page is not evidence of absence of a program.
7. **Phase 5 objectives (preview).**
   - Score 8 capability areas (0–3 or unknown) against the approved DMVMA profile:
     `artist_access_development`, `funding_resilience`, `local_promotion_events`,
     `wellness_accessibility`, `digital_utility_trust`, `marketing_outreach`,
     `partnerships`, `volunteer_sustainability`.
   - Draft recommendations (adopt / pilot / partner / monitor / avoid), each citing
     human-approved findings and checking whether DMVMA already has the capability.
   - Benchmarking is qualitative: never claim peers outperform DMVMA quantitatively.
   - A recommendation is published only if it is approved AND every cited finding is
     human-approved.

## Resume checklist (start of next session)

1. `docker compose up -d --wait`, then from `backend/`: `alembic upgrade head` (head
   `f82e40a94d7b`), `pytest -q`, `ruff check .`.
2. Read `CLAUDE.md`, this roadmap, and the private `private/HANDOVER.md` (pilot,
   organization-specific corrections, run reports, Firecrawl balance).
3. Check that nothing paid is pending: `run-summary <id>`, plus `usage_records` for the
   latest runs.
4. **Owner decisions still open:**
   - Phase 4 models, budget and approval point C.
   - Clarification of the 3 DMVMA-related records.
   - Independent labels (semantic calibration and ranking evaluation).
   - Approval of the deferred refreshes: stale embedding, PDF parsing, non-pilot research.
5. Start Phase 4 with the offline build first: schema and prompt, fakes, tests. Then a dry
   run, then a live run only after explicit approval.
