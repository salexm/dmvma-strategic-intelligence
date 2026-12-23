# How the pipeline works

From a list of organizations to a published recommendation. Everything on this page runs from the
command line. The dashboard only shows results and records review decisions.

```mermaid
flowchart TB
  L[List of organizations] --> R[Relevance ranking]
  R --> W[Website research]
  W --> X[Extraction by AI]
  X --> S1{Check 1: code<br/>quote found in the page?}
  S1 -- no --> F[Flagged, cannot count as supported]
  S1 -- yes --> S2[Check 2: a second AI model<br/>does the quote support the claim?]
  S2 --> S3{Check 3: a person}
  F --> S3
  S3 -- rejected or waiting --> N[Not used anywhere]
  S3 -- approved --> B[Benchmark]
  B --> G[Recommendation engine]
  G --> D[Draft] --> H{A person}
  H -- approved --> P[Published advice]
```

Run the commands from `backend/` as `../.venv/Scripts/python -m dmvma_intel.cli COMMAND`. Results go to
the database and to `private/`, which is never committed. Design decisions and reasons are in
[architecture.md](architecture.md).

## 1. Relevance ranking

Each organization gets 0 to 3 points for mission, audience, place, programs, way of working and
size. A criterion without evidence is **unknown**, not 0. The score is a weighted mean of the known
criteria, pulled toward the average when little is known. Separate, written rules assign the
category (close peer, role model, possible partner, ...). Labels from earlier analysts are never
used as input, so that a later comparison with human labels stays honest.

| Command | What it does |
|---|---|
| `ingest` | Loads the inventory. Safe to repeat. |
| `apply-corrections` | Applies facts the owner has checked, with their source |
| `rank` | Scores, categories, explanations, shortlist |
| `eval-template`, `eval-ranking` | Labeling sheet for an independent person, and metrics once it is filled in |

## 2. Website research

1. **robots.txt** is read before a site is touched. If it cannot be read, the site is left alone.
2. **Map** (1 credit) lists the site's addresses.
3. **Page selection** is a fixed, explained ranking: home, mission, programs, impact, funding,
   partners, membership, events. Login, legal, translated and PDF pages are left out.
4. **Reading** (1 credit per page) stores the text under a hash of its content. Unchanged text
   is not stored twice, and changed text is kept as a new version.
5. **Text comparison** with embeddings covers public pages only. It is provisional and does not
   influence the ranking in use.

| Command | What it does |
|---|---|
| `research --preset A` | Dry run: shows the planned credits and cost |
| `research --preset A --live` | Paid run. Needs approval each time. |
| `research --resume ID --live` | Continues an interrupted run without paying twice |
| `rank-hybrid`, `run-summary ID` | Text comparison from stored data; what a run did and cost |

**Spending limits.** Every paid request passes through one gate, `BudgetGuard`. It checks the limits
in `config/settings.toml` before sending, counts every retry, and reserves a 15% margin. A paid run
starts only if the whole plan fits the limits. Two requests at most run at the same time.

## 3. Evidence verification

**Extraction.** A model with a strict output format returns the topic, a claim, the exact quote,
whether the activity is current, past or planned, and any numbers or dates. Page text is marked
as data, the model has no tools, and identifiers come from code, never from the model.

| Check | Done by | What it establishes | What it does not |
|---|---|---|---|
| 1. Text match | Code | The quote is on the stored page. Numbers in the claim are in the quote. Nothing looks like an injected instruction. | That the claim is a fair reading |
| 2. Judgement | A different AI model | Whether the quote supports the claim, and how well | Anything beyond the quote. The label says "AI check", never "verified". |
| 3. Review | A person | Whether DMVMA may use the finding | |

- Only check 3 lets a finding into the benchmark. The database refuses to call a finding supported
  if check 1 failed.
- A reviewer's decision covers exactly the content they saw. If the page or the finding changes,
  the approval no longer counts.
- Standard notes such as "historical" or "self-reported" have fixed effects later. A note the code
  cannot read excludes the finding.
- Decisions are added to a history that cannot be edited.

| Command | What it does |
|---|---|
| `extract`, `assess` | Extraction and check 2. Dry run unless `--live` is given. |
| `consolidate-findings` | Links near-duplicates and conflicting numbers. Merges nothing. |
| `review-export`, `review-import FILE` | Review in a spreadsheet, as an alternative to the dashboard |
| `findings-summary` | Counts by status and topic |

## 4. Benchmark and recommendation engine

These steps are plain code. They make no AI or network calls, and the same input always gives
the same result. The rules are in `config/benchmark.toml` and carry a version.

**Benchmark.** For each organization and topic it states what is described as current, how broad
that is, how much evidence exists and how safely it can be read. These four readings are never
combined into a grade. No approved evidence means "not known". Organizations are not ranked.

**Recommendations.**

1. **Wording** comes from a private file, drafted with an AI assistant and corrected by the
   owner. The code treats it as untrusted.
2. **Checks before storing:** every source must be an approved finding that is still current.
   Amounts, percentages, claims of effect and organizations without a source are refused.
3. **Priority** combines four ratings with fixed weights:

   | Criterion | Weight |
   |---|---|
   | Fit with documented needs | 35% |
   | Strength of evidence | 25% |
   | Feasibility | 25% |
   | Lightness of effort | 15% |

   Evidence counts as moderate only if two organizations describe the *same* activity. With less
   than that, priority cannot be high. The result says whether other weights would change it.
4. **Review:** a new or changed recommendation is always a draft. Older versions are kept.
5. **Publication** is decided anew each time someone looks: the approval must match the exact
   content, and every source must still be approved, unchanged and current.

Approval means "accepted as advice". Whether to carry it out is up to leadership, and this
system does not record that decision.

| Command | What it does |
|---|---|
| `benchmark`, `recommend` | Benchmark only, or benchmark and recommendations |
| `recommend-review-export`, `recommend-review-import FILE` | Review in a spreadsheet |
| `strategy-report` | Private report of the drafts. With `--final`, approved items only. |
