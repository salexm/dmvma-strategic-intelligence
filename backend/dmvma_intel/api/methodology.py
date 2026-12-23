"""Plain-language explanations, built from the same configuration the benchmark uses."""

from __future__ import annotations

from dmvma_intel.api import schemas as out
from dmvma_intel.config import BenchmarkConfig


def _terms(*rows: tuple[str, str, str]) -> list[out.Term]:
    return [out.Term(value=v, label=label, meaning=meaning) for v, label, meaning in rows]


def describe(cfg: BenchmarkConfig) -> out.Methodology:
    b, s = cfg.benchmark, cfg.scoring
    return out.Methodology(
        method_version=cfg.version,
        states=_terms(
            ("observed", "Current", "Approved evidence describes it as happening now."),
            ("described", "Mentioned; delivery unclear", "It is mentioned, but not clearly as "
                                                         "something delivered today."),
            ("historical", "Past activity only", "Only past activity is described."),
            ("unknown", "Not known", "No approved evidence. This is a research gap, not proof "
                                     "that nothing is done.")),
        maturity=_terms(
            ("single_practice", "One practice", "One current practice is described."),
            ("multiple_practices", "Several practices", "Several current practices are described. "
                                                        "Breadth only, not quality.")),
        coverage=_terms(
            ("none", "None", "No approved findings."),
            ("limited", "Limited", f"Fewer than {b.coverage_moderate_units} distinct findings."),
            ("moderate", "Moderate", f"At least {b.coverage_moderate_units} distinct findings."),
            ("good", "Good", f"At least {b.coverage_good_units} distinct findings.")),
        confidence=_terms(
            ("low", "Low", "Little evidence, or evidence with important limits."),
            ("medium", "Medium", f"At least {b.confidence_medium_units} full findings from "
                                 f"{b.confidence_medium_pages} pages."),
            ("high", "High", "Would need independent sources. Not used today.")),
        priority=_terms(
            ("high", "High", f"Weighted rating of {s.high_min:g} or more out of 3."),
            ("medium", "Medium", f"Weighted rating of {s.medium_min:g} or more. Ideas with "
                                 "limited evidence cannot go higher."),
            ("low", "Low", "Below that. An order for discussion, not a probability.")),
        priority_weights=dict(s.weights), area_minimum_organizations=b.area_min_orgs,
        area_minimum_facts=b.area_min_units,
        qualification_tags=[out.QualificationTag(tag=t, caveat=r.caveat, takes_refs=r.takes_refs)
                            for t, r in cfg.tags.items()])
