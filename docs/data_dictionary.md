# Data Dictionary

The authoritative definitions are in `backend/dmvma_intel/models.py`. This file summarizes
meaning and rules. **INTERNAL** marks confidential columns that must not be sent to
external services without authorization.

## Status vocabularies

| Field | Values | Meaning |
|---|---|---|
| `impl_status` | implemented, historical, under_development, planned, unverified | Delivery stage of a claimed program (same scale as the DMVMA baseline) |
| `auto_status` | supported, partial, unsupported, contradicted, needs_review | Automated check result (deterministic match + LLM judge). Shown as "AI-checked", never "verified" |
| `review_status` | pending, approved, rejected | Human review; the only status that allows publication |
| `fetch_status` | ok, empty, not_found, blocked, http_error, robots_disallowed, error | Outcome of a page's latest fetch attempt |
| `operating_status` | active, historical, unverified, unknown | Whether an organization still operates. Set by owner-verified corrections, never inferred from a failed scrape |
| `research_mode` | automated, manual | Manual records (blocked, unresolvable or non-representative sites) are never automated research targets |
| `tier` | core_peer, strategic_benchmark, capability_analog, potential_partner, commercial_platform, low_relevance | Relationship to DMVMA; separate from the relevance score |
| `geo_scope` | dmv, us_regional, national, international, unknown | Normalized geography |
| `capability_area` | artist_access_development, funding_resilience, local_promotion_events, wellness_accessibility, digital_utility_trust, marketing_outreach, partnerships, volunteer_sustainability | The 8 benchmarking priorities |
| `action` | adopt, pilot, partner, monitor, avoid | Recommendation type |

Scores use a 0–3 scale. **NULL means unknown, never 0**; 0 is reserved for a verified lack.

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
| `findings` | Claim + evidence excerpt + automated check + human review | Must reference a stored snapshot (FK), which proves the source was collected |
| `benchmark_scores` | Score per org × capability area × rubric version | Coverage and evidence quality tracked separately from the score |
| `recommendations` | Recommendation fields + review status | `used_internal_context` audits the external-processing gate |
| `recommendation_findings` | Links recommendations to supporting findings | A finding can't be deleted while cited |
| `usage_records` | Every billable attempt (or dry-run plan, or cache hit) | Credits, tokens, estimated USD (OpenAI only), org, target URL, attempt number, error label |
| `user_roles` | Supabase user → admin/viewer | Used in Phase 8 |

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
