"""Real-data tests for the deterministic rationale."""

from __future__ import annotations

from orchestrate.allocation import build_allocation
from orchestrate.metrics import build_case_metrics
from orchestrate.plan.comparisons import comparison_entries
from orchestrate.plan.creative import creative_recommendations
from orchestrate.plan.narrative import build_rationale


def rationale(store, case_id: str, *, source: str = "sample") -> str:
    bundle = store.bundle(case_id, source=source)
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    creative = creative_recommendations(bundle, metrics, plan)
    comparisons = comparison_entries(bundle, metrics, plan, creative)
    return build_rationale(bundle, metrics, plan, comparisons)


def test_rationale_names_allocation_and_rejected_alternative(store):
    text = rationale(store, "case_01")
    assert "Fund ad_13" in text and "ad_12" in text
    assert "12.00%" in text and "10% limit" in text
    assert "2026-06-08" in text and "after the 2026-06-07 deadline" in text
    assert "$15 stays unallocated" in text


def test_hold_rationale_when_nothing_is_fundable(store):
    text = rationale(store, "case_13")
    assert "Hold" in text
    assert "$200 stays unallocated" in text
    assert "25.00%" in text


def test_test_affordability_sentences(store):
    assert "with $10 to spare" in rationale(store, "case_636")
    assert "$20 short" in rationale(store, "case_637")


def test_option_plan_rationale(store):
    text = rationale(store, "case_293", source="scored")
    assert "Boston text+Seattle video" in text
    assert "20 orders" in text
    assert "10.00% rollout" in text


def test_every_sample_rationale_is_non_empty(store):
    for case_id in store.sample_case_ids():
        assert rationale(store, case_id).strip()
