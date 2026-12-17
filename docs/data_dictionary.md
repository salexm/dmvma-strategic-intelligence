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
| `tier` | core_peer, strategic_benchmark, capability_analog, potential_partner, commercial_platform, low_relevance | Relationship to DMVMA; separate from the relevance score |
| `geo_scope` | dmv, us_regional, national, international, unknown | Normalized geography |
| `capability_area` | artist_access_development, funding_resilience, local_promotion_events, wellness_accessibility, digital_utility_trust, marketing_outreach, partnerships, volunteer_sustainability | The 8 benchmarking priorities |
| `action` | adopt, pilot, partner, monitor, avoid | Recommendation type |

Scores use a 0–3 scale. **NULL means unknown, never 0**; 0 is reserved for a verified lack.

## Tables

| Table | Purpose | Notes |
|---|---|---|
| `organizations` | One row per resolved organization from the source inventory, plus DMVMA (`is_reference`) | `inventory_row`, `source_records` are **INTERNAL**. `data_conflicts` keeps contradictions visible. Ranking fields hold the current assessment |
| `org_embeddings` | Embedding vectors (`real[]`) | `source` records which text was embedded (data-origin audit) |
| `research_runs` | One row per CLI pipeline run | Caps, counts, dry-run flag, status |
| `source_pages` | Pages discovered per organization | Unique per (org, normalized URL) |
| `content_snapshots` | Scraped markdown per page per content hash | Unchanged content is not stored twice |
| `findings` | Claim + evidence excerpt + automated check + human review | Must reference a stored snapshot (FK), which proves the source was collected |
| `benchmark_scores` | Score per org × capability area × rubric version | Coverage and evidence quality tracked separately from the score |
| `recommendations` | Recommendation fields + review status | `used_internal_context` audits the external-processing gate |
| `recommendation_findings` | Links recommendations to supporting findings | A finding can't be deleted while cited |
| `usage_records` | Every billable call (or dry-run plan, or cache hit) | Credits, tokens, estimated USD |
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
| `ranking_version` | Version of the frozen configuration that produced the scores |

Not used as ranking features (label-leakage guard): prior classifications, inventory
categories, "overlap with DMVMA" notes, prior findings, and source references.
