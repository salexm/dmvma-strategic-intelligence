# Data Dictionary

The authoritative definitions are in `backend/dmvma_intel/models.py`. This file summarizes
meaning and rules. **INTERNAL** marks confidential columns that must not be sent to
external services without authorization.

## Status vocabularies

| Field | Values | Meaning |
|---|---|---|
| `impl_status` | implemented, historical, under_development, planned, unverified, unknown | Delivery stage of a claimed program (same scale as the DMVMA baseline). `unknown`: the source does not say, and it is never assumed to be implemented |
| `auto_status` | supported, partial, unsupported, contradicted, needs_review | Automated check result (deterministic match + LLM judge). Shown as "AI-checked", never "verified" |
| `review_status` | pending, approved, rejected | Human review; the only status that allows publication |
| `fetch_status` | ok, empty, not_found, blocked, http_error, robots_disallowed, error | Outcome of a page's latest fetch attempt |
| `operating_status` | active, historical, unverified, unknown | Whether an organization still operates. Set by owner-verified corrections, never inferred from a failed scrape |
| `research_mode` | automated, manual | Manual records (blocked, unresolvable or non-representative sites) are never automated research targets |
| `match_method` | exact, normalized, fuzzy, not_found | How Stage A located an excerpt in the stored text. Only exact or normalized counts as verbatim |
| `evidence_state` | current, stale | Stale: the cited snapshot is no longer the latest for its page, or the page is excluded |
| extraction `status` | succeeded, refused, truncated, invalid, filtered | Outcome of one structured-extraction call. Failures are cached, so they are not paid for twice |
| assessment `verdict` | supported, partial, unsupported, uncertain | Stage B AI evidence assessment (AI-checked, not verification) |
| review `decision` | approved, rejected | Human review decision (append-only history) |
| `tier` | core_peer, strategic_benchmark, capability_analog, potential_partner, commercial_platform, low_relevance | Relationship to DMVMA; separate from the relevance score |
| `geo_scope` | dmv, us_regional, national, international, unknown | Normalized geography |
| `capability_area` | artist_access_development, funding_resilience, local_promotion_events, wellness_accessibility, digital_utility_trust, marketing_outreach, partnerships, volunteer_sustainability | The 8 benchmarking priorities |
| `action` | adopt, pilot, partner, monitor, avoid | Recommendation type. `adopt` needs at least moderate evidence |
| assessment `state` | observed, described, historical, unknown | Approved evidence says: currently delivered / mentioned but delivery unclear / past only / no approved evidence (not "absent") |
| assessment `maturity` | single_practice, multiple_practices, NULL | Breadth of publicly described practices. Not quality or effectiveness; NULL = not known |
| assessment `coverage` | none, limited, moderate, good | How much approved evidence exists (duplicates count once) |
| `confidence` | low, medium, high | How safely a result can be read. `high` needs independent sources, so it is never assigned today |
| `evidence_strength` | limited, moderate, strong | Moderate needs at least two organizations describing the same activity, and a current example. Strong needs independent sources |
| recommendation `review_status` | pending, approved, rejected | A reviewer's judgement of the advice (wording and evidence). It is not a leadership decision to implement it, which is not stored |
| `inactive_reason` | superseded, removed_from_playbook | Why a recommendation version is no longer current |

Ranking scores use a 0–3 scale. **NULL means unknown, never 0**; 0 is reserved for a verified
lack. Recommendation ratings (0–3) are structured judgements used for ordering, never
probabilities.

## Tables

| Table | Purpose | Notes |
|---|---|---|
| `organizations` | One row per resolved organization from the source inventory, plus DMVMA (`is_reference`) | `inventory_row`, `source_records` are **INTERNAL**. `data_conflicts` keeps contradictions visible. Ranking fields hold the current assessment |
| `org_embeddings` | Pooled organization vectors (`real[]`) | `source = public_web`; `snapshot_ids`, `chunk_count` and `prep_version` record exactly which public pages were embedded |
| `chunk_embeddings` | Embedding cache, one row per (chunk hash, model, prep version) | Content-addressed: unchanged text is never re-embedded |
| `research_runs` | One row per CLI pipeline run | Config (targets, versions), caps, summary counts, dry-run flag, status |
| `site_maps` | Firecrawl map results per org per distinct link set | `mapped_at` first seen, `last_seen_at` latest confirmation; `request_limit` makes a result that filled a smaller limit (possibly truncated) a cache miss |
| `source_pages` | Selected pages per organization | Unique per (org, normalized URL); `selection_rank/score/reason` explain the selection; `fetch_status` records the latest attempt; `excluded_reason` (off-site redirect, parked, placeholder, or `owner:` exclusion) keeps the content out of evidence and embeddings |
| `content_snapshots` | Scraped markdown per page per content hash | **Untrusted text.** `fetched_at` first seen, `last_seen_at` latest confirmation; a changed page adds a row (history) |
| `ranking_results` | Versioned ranking outputs (`hybrid-v1-provisional`, `hybrid-v2-provisional`) | `method` hybrid or rule_only; `score` is NULL for rule_only (never compared with hybrid scores); `rule_score` = unchanged rules-v2; `research_coverage` + `research_flags` kept separate from relevance; cosine NULL = unavailable |
| `findings` | Claim + primary evidence + automated check + human review | Must reference a stored snapshot (FK). Deduplicated per org by `claim_hash` (capability area + normalized claim). Has `capability_area`, `category` (finding type), `metrics` and `date_mentions` (only values found verbatim in the excerpt), `flags`, `stage_a_passed`, `evidence_state`. CHECK: `auto_status = 'supported'` requires `stage_a_passed` |
| `extractions` | One structured-extraction call per (snapshot chunk, model, prompt, schema) | The cache key includes the hash of the exact text sent. Stores the validated output, tokens and cost |
| `finding_evidence` | Every excerpt supporting a finding | Offsets into the versioned evidence text, `match_method`/`score`, per-excerpt `stage_a_passed` and `flags`. Independent sources are kept when claims are deduplicated |
| `finding_assessments` | Stage B verdict per evidence row and model/prompt version | `overstates`, `status_mismatch`, `rationale`. Cached; earlier versions kept |
| `finding_reviews` | Append-only human review history | Decision, previous status, reviewer, note, content hash reviewed, source file (`web` for the dashboard). `reviewer_user_id` is the signed-in account; NULL for CSV imports |
| `finding_links` | Derived relations between two findings of one org: `equivalent`, `possible_duplicate`, `metric_conflict` | Recomputed by `consolidate-findings`. `detail` holds similarity, or both figures with sources, periods and possible explanations. Findings are never merged or rewritten |

Review notes carry standard qualification tags. They never change a finding's content.
`evidence.py` enforces them from the rules in `config/benchmark.toml` and **fails closed**: an
unknown or malformed tag, or a free-text note without a tag, excludes the finding from Phase 5.

| Tag | Meaning |
|---|---|
| `Q-HIST` | Historical agreement or sponsorship; not evidence of current funding |
| `Q-ADVERTISED` | Advertised price or donation mechanism; not evidence of actual revenue |
| `Q-SELF-REPORTED` | Self-reported by the organization; not independently verified |
| `Q-CURRENCY` | Currency not stated; confirm before any cross-country financial comparison |
| `Q-NO-OUTCOME` | Description only; does not establish effectiveness, sustainability or outcomes |
| `Q-STATUS-UNKNOWN` | Delivery status unknown; keep as unknown |
| `Q-COUNT-ONCE #…` | Has duplicate or equivalent variants (listed); count once |
| `Q-QUALITATIVE` | Qualitative use only; a dropped numeric metric must not be restored without validation |
| `Q-FUND-SPECIFIC` | Applies only to the specific fund's advertised procedures |

`findings.dup_group` / `dup_kind` (equivalent or ambiguous) organize review and allow an
assessment to be reused only for equivalent claims citing the identical excerpt
(`finding_assessments.reused_from_id`). `finding_assessments.area_fits` records the judge's
view of the capability area. Areas are never changed automatically.
| `capability_assessments` | What approved evidence shows per org × capability area × method version | Derived and idempotent. `state`, `maturity`, `coverage` and `confidence` are separate; CHECKs keep `unknown` free of maturity, coverage and confidence. Holds no DMVMA profile text. Replaced the unused `benchmark_scores` |
| `recommendations` | One row per version of a recommendation (`key`, `version`) | One current version per key. `priority_detail` holds ratings, weights, reasons, caps and weight sensitivity. **INTERNAL**: `summary`, `relevance_to_dmvma`, `dmvma_needs`, `dmvma_overlap_note` (`contains_internal_context`). `generator` records how it was produced |
| `recommendation_findings` | Citations | Snapshot of the approved content hash, review and tags at citation time; a finding can't be deleted while cited |
| `recommendation_reviews` | Append-only human review history | Same contract as `finding_reviews`, including `reviewer_user_id`; `content_hash` covers exactly what was reviewed |
| `usage_records` | Every billable attempt (or dry-run plan, or cache hit) | Credits, tokens, estimated USD (OpenAI only), org, target URL, attempt number, error label |
| `user_roles` | Signed-in user → admin/reviewer/viewer | No row means no access. The role is read from here on every request |
| `user_role_events` | Append-only history of access changes | Who changed whose role; `actor_user_id` NULL = command line |
| `app_environment` | One row: `internal` or `demo` | The API refuses to start if it does not match its own mode |

## Source inventory (private input, not in this repository)

The organization inventory is a confidential spreadsheet kept in the gitignored `data/`
folder. Ingestion maps its organization rows to `organizations` and its per-source
provenance rows to `organizations.source_records`.

Ingestion rules: the literal "Unknown" becomes NULL; pipe-delimited cells are split;
`utm_*` tracking parameters are stripped from URLs; conflicting values are kept in
`data_conflicts` rather than resolved.

### `data_conflicts` entries

| `field` | Meaning |
|---|---|
| `website` | The inventory row lists URLs on more than one domain. The first is kept as primary. |
| `website_across_sources` | Evidence rows give a different domain than the inventory row |
| `geography` | Multiple recorded locations map to different scopes |
| `self_reference` | Descriptive text mentions DMVMA. The entry stays unclassified until reviewed. |

### Ranking fields (`organizations`)

| Column | Meaning |
|---|---|
| `relevance_score` | Ranking score 0–3: `coverage × raw + (1 − coverage) × prior` |
| `relevance_coverage` | Share of criterion weight that has evidence (0–1) |
| `criterion_scores` | Per criterion: score (0–3 or null), weight, matched evidence terms, note |
| `relevance_explanation` | Summary, contributions, unknown criteria, capability areas, tier reason, keyword-baseline score |
| `tier`, `tier_source` | Rule-assigned tier (`auto`), or a human override (`manual`) that re-ranking never overwrites |
| `is_shortlisted` | Set by `rank`: the Stage-A validation shortlist that research preset A targets |
| `ranking_version` | Version of the frozen configuration that produced the scores |

Not used as ranking features (label-leakage guard): prior classifications, inventory
categories, "overlap with DMVMA" notes, prior findings, and source references.
