"""Real-data tests for analyzed findings and proposed test designs."""

from __future__ import annotations

from orchestrate.allocation import build_allocation
from orchestrate.metrics import build_case_metrics
from orchestrate.plan.comparisons import comparison_entries
from orchestrate.plan.creative import creative_recommendations


def entries(store, case_id: str, *, source: str = "sample"):
    bundle = store.bundle(case_id, source=source)
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    creative = creative_recommendations(bundle, metrics, plan)
    return bundle, comparison_entries(bundle, metrics, plan, creative)


def test_case_01_has_analyzed_and_proposed(store):
    _, result = entries(store, "case_01")
    statuses = [entry.status for entry in result]
    assert statuses == ["analyzed", "proposed"]
    analyzed, proposed = result
    assert analyzed.comparison_id == "ab-test_01"
    assert analyzed.arms == ("arm_01", "arm_02")
    assert "arm_01" in analyzed.finding
    assert "12.00%" in analyzed.finding
    assert proposed.comparison_id is None
    assert proposed.decision_rule


def test_case_without_ab_and_without_ask_is_empty(store):
    _, result = entries(store, "case_02")
    assert result == ()


def test_cost_fields_only_when_prices_are_given(store):
    _, fits = entries(store, "case_636")
    proposed = next(entry for entry in fits if entry.status == "proposed")
    assert proposed.estimated_cost_usd == 50
    assert proposed.available_for_test_usd == 60
    assert proposed.fits_budget is True

    _, short = entries(store, "case_637")
    proposed = next(entry for entry in short if entry.status == "proposed")
    assert proposed.estimated_cost_usd == 50
    assert proposed.available_for_test_usd == 30
    assert proposed.fits_budget is False


def test_no_analyzed_entry_for_pending_comparison(store):
    # ab-test_58 has an arm settling after the deadline.
    _, result = entries(store, "case_58", source="scored")
    assert all(entry.status != "analyzed" for entry in result)
