"""Ranking evaluation against a small, private, human-labelled set.

Labels live in ``private/eval/ranking_labels.csv`` (gitignored). The template is *blind*:
it omits model scores, tiers and ranks, and is shuffled, so the labeller isn't anchored
by the system they are evaluating.

Metrics (restricted to labelled organizations):
- precision@k: share of the method's top-k that humans rated relevant (label ≥ 2)
- NDCG@k: rank quality with graded gains 2^label − 1 (rewards putting 3s above 2s)
- tier accuracy and macro-F1 for the rule-based tiering
With ~15–20 labels these are directional signals, not statistically robust estimates.
"""

from __future__ import annotations

import csv
import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from dmvma_intel.models import TIERS

LABEL_COLUMNS = ("normalized_name", "organization", "website", "label_relevance_0_3",
                 "label_tier", "labeler_notes")
RELEVANT_AT = 2


def precision_at_k(ranked: Sequence[str], relevant: set[str], k: int) -> float:
    top = list(ranked)[:k]
    return sum(1 for r in top if r in relevant) / k if k else 0.0


def dcg(gains: Sequence[float]) -> float:
    return sum(g / math.log2(i + 2) for i, g in enumerate(gains))


def ndcg_at_k(ranked: Sequence[str], labels: Mapping[str, int], k: int) -> float:
    gains = [2 ** labels.get(r, 0) - 1 for r in list(ranked)[:k]]
    ideal = sorted((2 ** v - 1 for v in labels.values()), reverse=True)[:k]
    best = dcg(ideal)
    return dcg(gains) / best if best else 0.0


def macro_f1(truth: Sequence[str], predicted: Sequence[str]) -> float:
    classes = sorted(set(truth))
    scores = []
    for c in classes:
        tp = sum(t == c and p == c for t, p in zip(truth, predicted, strict=True))
        fp = sum(t != c and p == c for t, p in zip(truth, predicted, strict=True))
        fn = sum(t == c and p != c for t, p in zip(truth, predicted, strict=True))
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        scores.append(2 * precision * recall / (precision + recall) if precision + recall else 0.0)
    return sum(scores) / len(scores) if scores else 0.0


@dataclass(frozen=True)
class Label:
    key: str
    relevance: int
    tier: str | None


def load_labels(path: Path) -> list[Label]:
    labels = []
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            raw = (row.get("label_relevance_0_3") or "").strip()
            if not raw:
                continue  # unlabelled rows are skipped, not treated as 0
            relevance = int(raw)
            if relevance not in (0, 1, 2, 3):
                raise ValueError(f"relevance must be 0–3, got {raw!r} for {row['organization']}")
            tier = (row.get("label_tier") or "").strip() or None
            if tier is not None and tier not in TIERS:
                raise ValueError(f"unknown tier {tier!r} for {row['organization']}")
            labels.append(Label(row["normalized_name"], relevance, tier))
    return labels


def evaluate(labels: Sequence[Label], method_scores: Mapping[str, Mapping[str, float]],
             predicted_tiers: Mapping[str, str | None], k_precision: int = 5,
             k_ndcg: int = 10) -> dict[str, object]:
    keys = [lab.key for lab in labels]
    graded = {lab.key: lab.relevance for lab in labels}
    relevant = {k for k, v in graded.items() if v >= RELEVANT_AT}
    report: dict[str, object] = {"n_labelled": len(labels), "n_relevant": len(relevant),
                                 "methods": {}}
    for method, scores in method_scores.items():
        ranked = sorted((k for k in keys if k in scores), key=lambda k: -scores[k])
        report["methods"][method] = {  # type: ignore[index]
            f"precision@{k_precision}": round(precision_at_k(ranked, relevant, k_precision), 3),
            f"ndcg@{k_ndcg}": round(ndcg_at_k(ranked, graded, k_ndcg), 3),
        }
    tiered = [lab for lab in labels if lab.tier]
    if tiered:
        truth = [lab.tier or "" for lab in tiered]
        pred = [predicted_tiers.get(lab.key) or "unclassified" for lab in tiered]
        report["tier_accuracy"] = round(
            sum(t == p for t, p in zip(truth, pred, strict=True)) / len(tiered), 3)
        report["tier_macro_f1"] = round(macro_f1(truth, pred), 3)
        report["n_tier_labels"] = len(tiered)
    return report


def stratified_sample(
    by_tier: Mapping[str | None, Sequence[str]],
    per_tier: Mapping[str | None, int],
    must_include: Sequence[str],
    seed: int = 17,
) -> list[str]:
    """Deterministic sample spanning tiers and score ranges (input lists sorted by score)."""
    rng = random.Random(seed)
    chosen = list(dict.fromkeys(must_include))
    for tier, n in per_tier.items():
        pool = [k for k in by_tier.get(tier, []) if k not in chosen]
        if not pool or n <= 0:
            continue
        if len(pool) <= n:
            chosen += pool
            continue
        # top, bottom, then random middle: covers easy and hard cases
        picks = [pool[0], pool[-1]][:n]
        middle = pool[1:-1]
        picks += rng.sample(middle, max(0, n - len(picks)))
        chosen += picks
    rng.shuffle(chosen)
    return chosen


def write_label_template(path: Path, rows: Sequence[Mapping[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=LABEL_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in LABEL_COLUMNS})
