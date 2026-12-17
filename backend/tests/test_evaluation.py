from __future__ import annotations

import pytest

from dmvma_intel.evaluation import (
    Label,
    evaluate,
    load_labels,
    macro_f1,
    ndcg_at_k,
    precision_at_k,
    stratified_sample,
    write_label_template,
)


def test_precision_at_k() -> None:
    assert precision_at_k(["a", "b", "c", "d"], {"a", "c"}, 2) == 0.5
    assert precision_at_k(["a", "b"], {"a", "b"}, 2) == 1.0


def test_ndcg_rewards_correct_graded_order() -> None:
    labels = {"a": 3, "b": 2, "c": 0}
    assert ndcg_at_k(["a", "b", "c"], labels, 3) == pytest.approx(1.0)
    assert ndcg_at_k(["c", "b", "a"], labels, 3) < ndcg_at_k(["b", "a", "c"], labels, 3) < 1.0


def test_macro_f1_weights_classes_equally() -> None:
    truth = ["core_peer", "core_peer", "core_peer", "capability_analog"]
    assert macro_f1(truth, truth) == 1.0
    # core_peer: P=0.75, R=1.0 → F1=0.857; capability_analog never predicted → F1=0
    assert macro_f1(truth, ["core_peer"] * 4) == pytest.approx((6 / 7) / 2)


def test_label_round_trip_skips_blank_rows_and_validates(tmp_path) -> None:
    path = tmp_path / "labels.csv"
    write_label_template(path, [{"normalized_name": "a", "organization": "A"},
                                {"normalized_name": "b", "organization": "B"}])
    text = path.read_text(encoding="utf-8").replace("a,A,,,,", "a,A,,3,core_peer,")
    path.write_text(text, encoding="utf-8")
    assert load_labels(path) == [Label("a", 3, "core_peer")]
    path.write_text(text.replace(",3,", ",7,"), encoding="utf-8")
    with pytest.raises(ValueError, match="0–3"):
        load_labels(path)


def test_evaluate_compares_methods_on_labelled_orgs_only() -> None:
    labels = [Label("a", 3, "core_peer"), Label("b", 0, "low_relevance"), Label("c", 2, None)]
    good = {"a": 2.9, "c": 2.0, "b": 0.1, "unlabelled": 3.0}
    bad = {"a": 0.1, "c": 0.2, "b": 2.9}
    report = evaluate(labels, {"good": good, "bad": bad},
                      {"a": "core_peer", "b": "potential_partner"}, k_precision=2, k_ndcg=3)
    assert report["methods"]["good"]["precision@2"] == 1.0
    assert report["methods"]["good"]["ndcg@3"] > report["methods"]["bad"]["ndcg@3"]
    assert report["tier_accuracy"] == 0.5 and report["n_tier_labels"] == 2


def test_stratified_sample_is_deterministic_and_includes_required() -> None:
    by_tier = {"core_peer": [f"c{i}" for i in range(10)], None: ["u1", "u2"]}
    first = stratified_sample(by_tier, {"core_peer": 3, None: 1}, ["must"])
    assert first == stratified_sample(by_tier, {"core_peer": 3, None: 1}, ["must"])
    assert "must" in first and {"c0", "c9"} <= set(first) and len(first) == 5
