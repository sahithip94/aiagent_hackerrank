"""Tests for creative-request integration in the conversational presentation.

All tests use the local dataset. No Gemini client is created or called.
"""

from __future__ import annotations

from orchestrate.nl import service as tester
from orchestrate.nl.adapter import AdaptedCase, adapt_case
from orchestrate.allocation import build_allocation
from orchestrate.metrics import build_case_metrics
from orchestrate.plan import build_final_row, final_row_to_output
from orchestrate.plan.citations import build_citation_index
from orchestrate.nl.validator import NormalizedRequest

USER = (
    "IKEA wants to spend $500 in New York. Find the best-performing ads, "
    "preserve the existing rejection-rate requirements and recommend a "
    "creative strategy."
)

INTERNAL_ID_PREFIXES = (
    "case_",
    "scope_",
    "delivery_",
    "outcome-report_",
    "secondary-report_",
    "video-segment_",
    "ad-limit_",
    "ab-test_",
)


def case_274(store):
    bundle = store.bundle("case_274")
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    row = build_final_row(bundle, metrics, plan)
    return bundle, metrics, plan, row


def test_creative_requested_generates_recommendation_for_case_274(store):
    bundle, metrics, plan, row = case_274(store)
    assert row.creative_recommendations == ()
    merged = tester.creative_presentation(
        bundle, metrics, plan, row, user_text=USER
    )
    assert len(merged.creative_recommendations) == 1
    recommendation = merged.creative_recommendations[0]
    assert recommendation.element
    assert recommendation.proposed_change
    assert merged.comparisons


def test_recommendation_has_valid_supporting_evidence(store):
    bundle, metrics, plan, row = case_274(store)
    merged = tester.creative_presentation(
        bundle, metrics, plan, row, user_text=USER
    )
    recommendation = merged.creative_recommendations[0]
    assert recommendation.source_id is not None
    assert build_citation_index(bundle).has(recommendation.source_id)
    assert any(
        reference.source_id == recommendation.source_id
        for reference in merged.evidence_refs
    )


def _merged_output(store):
    bundle, metrics, plan, row = case_274(store)
    merged = tester.creative_presentation(
        bundle, metrics, plan, row, user_text=USER
    )
    return final_row_to_output(row), final_row_to_output(merged)


def test_allocations_stay_byte_identical(store):
    original, merged = _merged_output(store)
    assert merged["allocations_json"] == original["allocations_json"]


def test_decision_metrics_stay_byte_identical(store):
    original, merged = _merged_output(store)
    assert merged["decision_metrics_json"] == original["decision_metrics_json"]


def test_unallocated_budget_stays_byte_identical(store):
    original, merged = _merged_output(store)
    assert merged["unallocated_budget_usd"] == original["unallocated_budget_usd"]


def test_creative_requested_false_preserves_behavior(store):
    bundle, _, _, row = case_274(store)
    quiet, _ = tester.run_pipeline(
        store, bundle, verbose=False, creative_requested=False
    )
    assert quiet == row
    assert quiet.creative_recommendations == ()


def test_existing_creative_request_is_not_duplicated(store):
    bundle = store.bundle("case_01", source="sample")
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    row = build_final_row(bundle, metrics, plan)
    assert len(row.creative_recommendations) == 1

    merged = tester.creative_presentation(
        bundle, metrics, plan, row, user_text=USER
    )
    assert merged.creative_recommendations == row.creative_recommendations
    assert len(merged.creative_recommendations) == 1


def test_quiet_output_displays_creative_recommendation(store, capsys):
    bundle, _, _, _ = case_274(store)
    tester.run_pipeline(
        store,
        bundle,
        verbose=False,
        creative_requested=True,
        user_text=USER,
    )
    output = capsys.readouterr().out
    assert "Creative idea:" in output
    assert "Change:" in output
    assert "Why this creative:" in output


def test_user_facing_creative_lines_have_no_internal_ids(store, capsys):
    bundle, _, _, _ = case_274(store)
    tester.run_pipeline(
        store,
        bundle,
        verbose=False,
        creative_requested=True,
        user_text=USER,
    )
    output = capsys.readouterr().out
    creative_lines = [
        line
        for line in output.splitlines()
        if line.startswith(
            ("Creative idea:", "Change:", "Reference:", "Why this creative:")
        )
    ]
    assert creative_lines
    joined = "\n".join(creative_lines)
    for prefix in INTERNAL_ID_PREFIXES:
        assert prefix not in joined


def test_adapter_preserves_ad_copy(store):
    bundle = store.bundle("case_274")
    ad = next(item for item in bundle.client_ads if item.ad_id == "ad_01")
    assert ad.ad_copy

    normalized = NormalizedRequest(
        campaign_id=bundle.request.campaign_id,
        reference_case_id=bundle.request.case_id,
        budget_usd=bundle.request.budget_usd,
        include_scope_ids=(),
        exclude_scope_ids=(),
        objective=None,
        success_event=None,
        secondary_constraint=None,
        creative_requested=True,
        comparison_requested=False,
    )
    adaptation = adapt_case(bundle, normalized)
    assert isinstance(adaptation, AdaptedCase)
    assert adaptation.bundle.client_ads == bundle.client_ads


def test_temporary_question_is_not_persisted(store):
    bundle, metrics, plan, row = case_274(store)
    before = bundle.request.question
    tester.creative_presentation(bundle, metrics, plan, row, user_text=USER)
    assert bundle.request.question == before
