"""Real-data tests for the question-gated creative builder."""

from __future__ import annotations

from decimal import Decimal

from orchestrate.plan.citations import build_citation_index
from orchestrate.plan.creative import (
    asks_for_creative,
    creative_recommendations,
    format_interval,
    format_timestamp,
)
from orchestrate.allocation import build_allocation
from orchestrate.metrics import build_case_metrics

TARGETS = {"case_01", "case_30", "case_32", "case_33", "case_34", "case_636", "case_637"}


def test_timestamp_format():
    assert format_timestamp(3000) == "00:03"
    assert format_timestamp(4000) == "00:04"
    assert format_timestamp(7800) == "00:07.8"


def _seconds(text: str):
    minutes, _, rest = text.partition(":")
    return Decimal(minutes) * 60 + Decimal(rest)


def test_interval_ordinary():
    assert format_interval(3000, 4000) == "00:03\u201300:04"


def test_interval_boundary_is_exact_when_already_on_a_tenth():
    assert format_interval(34600, 35800) == "00:34.6\u201300:35.8"


def test_interval_half_way_rounds_inward():
    # 34.65 would round to 34.6 half-even; inward rounding must show 34.7.
    # 35.85 would round to 35.9 half-up; the end must floor to 35.8.
    assert format_interval(34650, 35850) == "00:34.7\u201300:35.8"


def test_interval_very_short_increases_precision():
    # 2.131s-2.132s is impossible at one or two decimals; use milliseconds.
    assert format_interval(2131, 2132) == "00:02.131\u201300:02.132"


def test_interval_collapsed_at_one_decimal_uses_two():
    assert format_interval(34500, 34540) == "00:34.5\u201300:34.54"


def test_interval_is_always_contained():
    cases = [
        (0, 0),
        (3000, 4000),
        (34600, 35800),
        (34650, 35850),
        (2131, 2132),
        (34500, 34540),
        (61023, 61024),
        (59999, 60001),
    ]
    for start_ms, end_ms in cases:
        text = format_interval(start_ms, end_ms)
        shown_start, _, shown_end = text.partition("\u2013")
        assert _seconds(shown_start) >= Decimal(start_ms) / 1000
        assert _seconds(shown_end) <= Decimal(end_ms) / 1000
        assert _seconds(shown_start) <= _seconds(shown_end)


def test_gate_matches_the_sample_split(store):
    fired = {
        case_id
        for case_id in store.sample_case_ids()
        if asks_for_creative(store.sample_requests.get(case_id).question)
    }
    assert fired == TARGETS


def test_no_recommendation_when_not_asked(store):
    bundle = store.bundle("case_02", source="sample")
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    assert creative_recommendations(bundle, metrics, plan) == ()


def test_recommendation_is_grounded_for_asked_case(store):
    bundle = store.bundle("case_01", source="sample")
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    recommendations = creative_recommendations(bundle, metrics, plan)
    assert len(recommendations) == 1
    recommendation = recommendations[0]
    assert recommendation.ad_variant_id == "ad_13"
    assert recommendation.element == "video opening"
    assert recommendation.source_id == "video-segment_02"
    assert recommendation.reference == "00:03\u201300:04"
    assert build_citation_index(bundle).has(recommendation.source_id)


def test_every_sample_recommendation_is_citable(store):
    for case_id in sorted(TARGETS):
        bundle = store.bundle(case_id, source="sample")
        metrics = build_case_metrics(bundle)
        plan = build_allocation(bundle, metrics)
        index = build_citation_index(bundle)
        for recommendation in creative_recommendations(bundle, metrics, plan):
            assert recommendation.source_id is None or index.has(
                recommendation.source_id
            )
            assert recommendation.proposed_change
            assert recommendation.element
