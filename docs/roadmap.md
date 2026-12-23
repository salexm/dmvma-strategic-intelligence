# Roadmap

Target: deployed MVP in about 30–45 development hours. Each phase ends with tests, a
results report, and a stop for review.

| # | Phase | Budget | Status | Live-API approval point |
|---|---|---|---|---|
| 1 | Foundation | 2.5 h | ✅ Done (2026-12-15) | — |
| 2 | Ingestion + Stage-A ranking | 4.5 h | ✅ Done, approved (2026-12-17) | — |
| 3 | Research pipeline + Stage-B ranking | 5.5 h | ✅ Done, approved (2026-12-20) | A, correction run, B: executed |
| 4 | Extraction + verification | 6 h | ✅ Done (2026-12-20): C1 + C2 run ($0.69); 35 findings human-approved | C1 extraction, C2 AI assessment: executed |
| 5 | Benchmark + recommendations | 5 h | ✅ Code done (2026-12-23); 9 draft recommendations still await human approval | D: not needed (no paid API call) |
| 6A–6B | Roles, sign-in, demo data; API and security tests | — | ✅ Done, approved (2026-12-23) | Real database migration: executed |
| 6C–6D | Dashboard (6 pages) | — | ✅ Done, approved (2026-12-23) | — |
| 6E | Docker, CI, deployment files, guides, final checks | — | ✅ Done, approved (2026-12-23) | E: demo deployment, not approved yet |
| M2 | Basic automated monitoring | 6–8 h | After MVP | GitHub secrets + schedule |

Phase 6 now covers the former phases 6–9 (API, frontend, security, deployment).

**Deferred until after the MVP:** Firecrawl Search discovery, Monitoring page, 990 and financial ingestion, append-only verification history,
larger eval sets, mypy in CI.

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

## Phase 4 results (2026-12-20, offline only; no paid request made)

- **Models**, verified 2026-12-20 on developers.openai.com: all current, 1.05M context,
  128k max output, strict Structured Outputs. Reasoning tokens are billed as output.
  - Extraction: `gpt-6.1-terra` at $1.00 / $5.00 per 1M input / output tokens, reasoning
    effort low.
  - Assessment: `gpt-6.2-sol` at $2.00 / $10.00, a stronger and different model than the
    extractor.
  - Fallback: `gpt-6-luna` at $0.10 / $0.50 is configured.
  - The retired `gpt-5` and `gpt-5-mini` are unpriced, so they can't be called.
- **Built:**
  - Strict-schema extraction over stored snapshots (Responses API, `store: false`, no
    tools); evidence text with contact details redacted; untrusted-data delimiters.
  - A confidentiality guard (public data only, plus a check against confidential profile
    text).
  - Stage A deterministic validation, deduplication with multi-source evidence, versioned
    caching, stale detection.
  - Stage B AI assessment and the Stage C review CSV round-trip with append-only history.
  - The `approved_findings()` gateway, and the CLI: `extract`, `assess`, `review-export`,
    `review-import`, `findings-summary` (all dry-run by default).
- **Schema:** migration `98b2511f3906`.
  - New tables: `extractions`, `finding_evidence`, `finding_assessments`, `finding_reviews`.
  - New `findings` columns; `impl_status` adds `unknown`.
  - CHECK: `supported` requires Stage A. RLS is enabled on every new table.
- **Tests:** 310 passed (54 new); ruff clean.
- **Dry run on the real pilot:**
  - 47 pages → 48 chunks, 153k characters of evidence text.
  - Extraction worst case $1.51 (every call at the output cap) → **$1.76 with margin, cap
    $2.00**. Realistic ≈ $0.43.
  - Assessment is planned after extraction from the real findings: realistic ≈ $1.04, high
    ≈ $2.17, cap $3.00.
  - **Total Phase 4 cap: $5.00.**

### Live run C1: extraction (2026-12-20; organization-level details are private)

- **Run:** 5 pilot orgs, 46 pages. One staff-listing page was skipped to minimize personal
  data; lines carrying contact details are dropped (text `evtext-v2`).
- **Calls:** 47 `gpt-6.1-terra` calls, all succeeded, no retries, under 4 minutes.
- **Tokens, provider-reported:** 71,649 input and 31,741 output (reasoning included).
  - **Estimated cost $0.230** at list price; the API does not return cost.
  - Plan was $1.50 worst case ($1.73 with margin) against a $2.00 cap.
- **Findings:** 265 unique, with 270 evidence rows (5 claims deduplicated across pages).
  - **Stage A: all 265 passed with exact verbatim matches.**
  - Flags: 22 `metric_not_in_excerpt` (metrics written as words, e.g. "five-day", have no
    digits to verify and are dropped); 2 `inferred`.
  - Delivery status: implemented 176, historical 45, unknown 29, planned 12,
    under_development 3.
- **Quality gap:** near-duplicate claims from the same excerpt are not merged. Matching is on
  exact normalized wording, so phrasings like "says…" or "states that…" stay separate.
- **Coverage:** 2 of 5 orgs have findings in all 8 areas; 1 org misses 1 area; 2 orgs miss
  4 areas each. Digital utility and partnerships are thin everywhere, and impact evidence
  is mostly self-reported totals.
- **C2 dry run** (actual findings): 270 items in 51 batches; worst case $2.32 ($2.67 with
  margin) against a $3.00 cap → fits.

### Consolidation and live run C2: assessment (2026-12-20; details private)

- **Offline additions:**
  - Near-duplicate grouping (reporting phrases and the org's own name ignored for
    comparison only). **Equivalent** = identical normalized content, or very similar with
    shared evidence. Otherwise the pair is a **possible duplicate** for review. Nothing is
    merged.
  - Conflicting aggregate metrics are linked, with likely explanations (reporting period,
    population, measurement definition). Prices, fees, discounts and eligibility rules are
    not compared.
  - Verdicts are reused only for equivalent claims citing the identical excerpt of the
    same snapshot.
  - `funding_resilience` = the organization's **own** revenue (`extract-v2`, not re-run on
    C1). Missing funding evidence is unknown, not absent.
  - Judge `judge-v2` adds `area_fits`. Review CSV gets priorities P1, P2, P3.
- **Real data, before C2:** 3 equivalent groups, 13 ambiguous groups, 7 metric-conflict
  links (all aggregate figures of one org). The first, looser rule produced 102 conflicts,
  almost all false positives (price tiers, eligibility durations), so it was tightened.
- **C2:** 51 `gpt-6.2-sol` calls, all succeeded, no retries.
  - **Tokens, provider-reported:** 119,829 input and 22,424 output.
  - **Estimated cost $0.464** (plan $2.37 worst case, $2.73 with margin, against a $3.00
    cap).
- **Verdicts (270 evidence rows):** 253 supported, 17 partial, 0 unsupported or uncertain.
- **Findings:** 248 supported, 17 partial.
  - Judge flags: 14 status mismatches (mostly announced programs worded as delivered),
    7 overstatements, 8 questioned capability areas.
  - All of it is AI-checked only; nothing is approved.
- **Phase 4 live total:** $0.694 (C1 $0.230 + C2 $0.464) of the $5.00 budget.
- **Human-review CSV:** P1 55, P2 19, P3 191 findings; all still pending.
- **Tests:** 335 passed; ruff clean.

### Human review (2026-12-20; details private)

- **Packet:** 46 strategically selected findings in 6 thematic batches, balanced across the
  5 pilot orgs. The owner reviewed them with AI assistance.
- **Result:** 35 approved (reviewer recorded, timestamped, append-only history); 230 still
  pending. 11 pending items need clarification.
  - One of those 11 cannot be approved yet: its stored metric is unrelated to its claim, so
    excluding the metric needs a correction mechanism (original kept, correction recorded)
    that does not exist yet.
- **Qualifications:** recorded as standard tags in the review notes (see the data
  dictionary). Claims, excerpts, statuses and assessments are unchanged.
- **Integrity checks:**
  - every review's content hash matches its finding;
  - all approved excerpts sit exactly at their stored offsets;
  - all snapshot hashes recompute correctly;
  - re-importing the same file is a no-op.
- **Bug found and fixed:** the review import corrupted multi-line excerpts (it split lines
  before CSV parsing). All-or-nothing validation rejected the whole file, so nothing was
  applied. A regression test now covers this.
- **Approved coverage by area:**

  | Area | Approved findings | Orgs covered |
  |---|---|---|
  | Artist development | 9 | 4 |
  | Funding mechanisms | 8 | 4 |
  | Events | 6 | 4 |
  | Wellness | 6 | 2 |
  | Partnerships | 2 | 2 |
  | Volunteers | 2 | 1 |
  | Digital | 1 | 1 |
  | Marketing | 1 | 1 |

- **Phase 5 readiness:** enough for a scoped, qualitative pilot on artist development,
  revenue mechanisms (not revenue), live events and wellness referral design. Not enough to
  score all 8 areas; digital, marketing, partnerships and volunteers stay unknown unless
  more findings are approved. No quantitative or outcome comparisons.

### Phase 4 limitations

- **Exact deduplication only.** It uses the normalized claim wording; paraphrased
  duplicates across pages remain for the reviewer to merge or reject.
- **Fuzzy matches are flagged, not verified.** They are shown with the real source span so
  a reviewer can check them.
- **Coverage gaps stay unknown.** Thin impact and partnership evidence from Phase 3 is
  reported as unknown. PDFs are not parsed.
- **No independent check of the extractor's choices.** Stage B checks support for what was
  extracted, not what was missed (recall); human review samples that.
- **Personal data is minimized but not removed.** Contact details are redacted, and the
  prompt forbids details about private individuals, but staff names on team pages can
  still reach the model.

## Phase 5 results (2026-12-23; details private)

- **Built (deterministic; no LLM or network calls at run time; $0 API cost):** evidence gate, qualitative
  benchmark, recommendation engine, review workflow, leadership report. Methodology
  `benchmark-v2`, migration `da8ac432941f`.
- **Evidence:** all 35 approved findings pass the gate (34 distinct findings). The tags are now
  enforced by code instead of relying on readers.
- **Benchmark:** 5 organizations × 8 areas = 40 assessments, of which 21 are "unknown". Four
  areas have enough evidence for recommendations (artist development, revenue mechanisms, live
  events, wellness and referrals). Digital, marketing, partnerships and volunteers do not.
- **Recommendations:** 9 drafts, all pending human review: 2 high and 7 medium priority. Only
  3 have evidence rated moderate; the rest are limited and say so.
- **Method changed once during development.** The first rule called evidence moderate when two
  organizations were cited, even for different practices. That overstated support, so v2
  requires the same activity. This made results stricter; nothing had been reviewed yet.
- **Tests:** 392 passed; ruff clean. Removing any of nine key safeguards makes a test fail.

- **External model exposure during development.** Claude Code accessed the private baseline and
  profile and drafted the recommendation wording. The development process was therefore not
  entirely local. Further sharing of confidential text needs the organization's authorization.
- **Owner review of the drafts (2026-12-23):** all nine kept as drafts, with wording clarified
  (two wellness drafts separated, "documented" defined as written notes, benefits kept as
  hypotheses). Priorities, confidence and evidence are unchanged. Code approval did not approve
  any recommendation, and reports now separate advice from leadership decisions.
- **Backup:** the pre-migration database backup was restored into a temporary database, matched
  the live data, and upgraded cleanly to the current schema.

### Phase 5 limitations

- All peer evidence is self-published, so confidence is never high and nothing shows
  effectiveness.
- Breadth is a lower bound: 230 collected findings are unreviewed and unused.
- Feasibility and effort ratings are the author's judgement. They are shown with reasons and
  need checking by people who know DMVMA's capacity.
- Practice matching uses a fixed vocabulary. A newly approved finding in different words can
  count towards coverage without matching a practice until the vocabulary is extended.
- A finding whose stored metric is unrelated to its claim can now be used safely (the metric is
  never shown), but it still needs a human approval first.

## Phase 6 results, steps 6A–6B (2026-12-23)

- **Access:** three roles, enforced in the API and again by PostgreSQL. A test built from the live
  schema calls every route without a token, without access and with each role.
- **API:** reading, review decisions, research usage (read-only) and access management. No route
  starts research or calls a model.
- **Sign-in:** checked end to end with a real, throwaway Supabase Auth server.
- **Demo:** 60 fictional organizations, no administrator, resettable reviews.
- **Rehearsal on a restored copy of the real database:** the copy matched live data; the migration
  changed no existing value; every endpoint handled the real records; no draft reached a viewer.
- **Real database migrated** after the owner's approval and a check that the backup equals live
  data. No existing row changed. Local sign-in is set up and listens on this computer only.

## Phase 6 results, steps 6C–6D (2026-12-23)

- **Dashboard:** six pages, a demo build and an internal build. Built, tested and photographed with
  invented data only.
- **API additions:** a filter for organizations without a relevance rating, counts per research
  status, and a switch for demo decisions that is off by default.
- **Tests:** 527 backend, 46 frontend unit, and 54 browser tests on desktop and phone sizes. Of the
  browser tests, 52 ran with demo decisions on and the 2 read-only ones with decisions off.
- **Sign-in in a real browser:** checked against a throwaway sign-in server and an empty database.
- **Found and fixed by these checks:** tables that the keyboard could not scroll, focus lost after
  closing the evidence panel, links too small to tap, and missing headings on "not found" pages.

## Project status: complete (2026-12-23)

- All planned phases are built, tested, approved and pushed. All five CI jobs pass on GitHub.
- The owner checked all six pages of the internal dashboard with real data; all loaded correctly.
- **Final backup:** checksum verified and restored into a separate database server. All 23 tables,
  constraints, access rules and review histories match the live database.
- **Wording:** "independent facts" is now "distinct findings", because the sources are the
  organizations' own websites. Stored research data was not edited, and a re-run on the restored
  copy left all nine drafts unchanged.
- **Not part of completion, each a separate decision:** approving recommendations, deploying the
  demo, further paid research.

## Phase 6 results, step 6E (2026-12-23)

- **Containers:** the internal environment and the demo each start with one command. The internal
  one was tested with a throwaway database, sign-in server and accounts, not with real data.
- **Demo hosting:** `render.yaml` matches Render's published schema. The seed was tested on
  Supabase's PostgreSQL image with a login that is not a superuser. **Nothing is deployed.**
- **Found and fixed on the way:** the database driver did not verify certificates; Supabase's
  default rights would have opened two tables and five functions to its web roles; a forgotten
  password could not be replaced (`local_setup set-password`).
- **CI:** five jobs (backend, frontend, browser, containers, secrets). All of them pass
  on GitHub.
- **Documents:** pipeline, security, deployment, and a guide for leadership.
- **Tests:** 537 backend, 46 frontend unit and 54 browser tests. Of the browser tests, 48 ran
  against the read-only demo containers, and 52 with decisions on.

### Phase 6 limitations

- The internal API works on one computer only, by design.
- Access is managed on the command line or through the API; the dashboard has no page for it.
- The demo rate limit trusts a forwarded address, which can be faked. A shared ceiling for all
  visitors limits the effect.
- Demo visitors see each other's changes until the next reset.

## Resume checklist (start of next session)

1. `docker compose up -d --wait`, then from `backend/`: `pytest -q`, `ruff check .`.
2. Read `CLAUDE.md`, this roadmap and the private `private/HANDOVER.md` (review packet,
   pending clarifications, approved coverage).
3. **Owner decisions open:**
   - Approve or reject each of the 9 draft recommendations (`recommend-review-export` →
     decisions → `recommend-review-import`). Until then `strategy-report --final` refuses.
   - Whether to approve more pending findings first (digital, marketing, partnerships,
     volunteers).
   - Clarification of the 11 pending items.
   - The finding whose stored metric is unrelated to its claim stays pending by owner decision.
   - Still open from earlier phases: the 3 DMVMA-related records, independent labels, and
     the deferred Phase 3 refreshes.
4. Phase 6: the real database is at head `5b1f0c7e9a42`. All steps are done.
   Deploying the demo needs its own approval ([deployment.md](deployment.md)).
