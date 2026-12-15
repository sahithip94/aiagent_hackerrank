"""Tests for the experimental request-interpretation validator."""

from __future__ import annotations

from decimal import Decimal

import pytest

from orchestrate.nl.validator import CLARIFICATION, ERROR, WARNING, validate_interpretation

SOURCE = (
    "Give me a $150 plan for New York City only. "
    "Keep the same objective and limit."
)


def base_payload() -> dict:
    """A fully explicit, valid interpretation for case_02 (campaign_01)."""
    return {
        "campaign_id": "campaign_01",
        "reference_case_id": "case_02",
        "budget_usd": "150",
        "include_locations": ["New York City"],
        "exclude_locations": [],
        "objective": "cost_per_outcome",
        "success_event": "confirmed_eligible_kit_request",
        "secondary_constraint": {
            "metric": "kit_request_rejection_rate",
            "operator": "<=",
            "limit": 8,
        },
        "creative_requested": False,
        "comparison_requested": False,
        "clarification_required": False,
        "clarification_question": None,
        "assumptions": [],
        "source_quotes": ["New York City only", "$150"],
    }


def codes(result, severity: str | None = None) -> set[str]:
    return {
        issue.code
        for issue in result.issues
        if severity is None or issue.severity == severity
    }


def test_valid_150_new_york_city_only(store):
    result = validate_interpretation(base_payload(), store=store, source_text=SOURCE)
    assert result.ok, result.issues
    assert result.issues == ()
    assert result.clarification_question is None
    assert result.normalized is not None
    assert result.normalized.budget_usd == Decimal("150")
    assert result.normalized.include_scope_ids == ("scope_54",)
    assert result.normalized.reference_case_id == "case_02"


def test_unknown_location(store):
    payload = base_payload()
    payload["include_locations"] = ["Atlantis"]
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "unknown_location" in codes(result, ERROR)


def test_contradictory_location_instructions(store):
    payload = base_payload()
    payload["exclude_locations"] = ["New York City"]
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "contradictory_location" in codes(result, ERROR)


def test_ineligible_location_is_rejected(store):
    payload = base_payload()
    payload["include_locations"] = ["Stockholm"]  # only an ineligible scope exists
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "location_not_eligible" in codes(result, ERROR)


@pytest.mark.parametrize("budget", ["-5", "abc", "1e3", "NaN", "Infinity", ""])
def test_invalid_budget(store, budget):
    payload = base_payload()
    payload["budget_usd"] = budget
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "invalid_budget" in codes(result, ERROR)


def test_budget_must_be_a_string(store):
    payload = base_payload()
    payload["budget_usd"] = 150.0
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "invalid_type" in codes(result, ERROR)


def test_unsupported_objective(store):
    payload = base_payload()
    payload["objective"] = "maximize_revenue"
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "unsupported_objective" in codes(result, ERROR)


def test_objective_must_match_the_selected_case(store):
    payload = base_payload()
    payload["objective"] = "net_value"
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "objective_not_supported" in codes(result, ERROR)


def test_missing_campaign_requests_clarification(store):
    payload = base_payload()
    payload["campaign_id"] = None
    payload["reference_case_id"] = None
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "missing_context" in codes(result, CLARIFICATION)
    assert result.clarification_question is not None


def test_unknown_campaign(store):
    payload = base_payload()
    payload["campaign_id"] = "campaign_99"
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "unknown_campaign" in codes(result, ERROR)


def test_ambiguous_request_requires_clarification(store):
    payload = base_payload()
    payload["campaign_id"] = "campaign_03"
    payload["reference_case_id"] = None
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "ambiguous_case" in codes(result, CLARIFICATION)
    assert result.clarification_question is not None
    assert result.normalized is None


def test_unknown_field_is_rejected(store):
    payload = base_payload()
    payload["allocation_usd"] = "150"
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "unknown_field" in codes(result, ERROR)


def test_quotes_must_be_verbatim(store):
    payload = base_payload()
    payload["source_quotes"] = ["New York City only"]
    ok = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert ok.ok
    wrong = validate_interpretation(
        payload, store=store, source_text="A different request."
    )
    assert not wrong.ok
    assert "quote_not_verbatim" in codes(wrong, ERROR)


def test_secondary_constraint_must_match_the_case(store):
    payload = base_payload()
    payload["secondary_constraint"] = {
        "metric": "kit_request_rejection_rate",
        "operator": ">=",
        "limit": 8,
    }
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "secondary_operator_conflict" in codes(result, ERROR)

    payload = base_payload()
    payload["secondary_constraint"] = {
        "metric": "not_a_metric",
        "operator": "<=",
        "limit": 8,
    }
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "unknown_secondary_metric" in codes(result, ERROR)


def test_case_campaign_mismatch(store):
    payload = base_payload()
    payload["campaign_id"] = "campaign_03"
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "campaign_case_mismatch" in codes(result, ERROR)


def test_explicit_secondary_limit_is_kept_and_warned(store):
    payload = base_payload()
    payload["secondary_constraint"] = {
        "metric": "kit_request_rejection_rate",
        "operator": "<=",
        "limit": 5,
    }
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert result.ok
    assert "secondary_limit_override" in codes(result, WARNING)
    assert result.normalized.secondary_constraint == (
        "kit_request_rejection_rate",
        "<=",
        Decimal("5"),
    )


def test_unspecified_constraints_are_warned_not_silently_inherited(store):
    payload = base_payload()
    payload["objective"] = None
    payload["success_event"] = None
    payload["secondary_constraint"] = None
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert result.ok
    assert "inherited_constraint" in codes(result, WARNING)
    assert result.normalized.objective is None
    assert result.normalized.success_event is None
    assert result.normalized.secondary_constraint is None


def test_clarification_flag_consistency(store):
    payload = base_payload()
    payload["clarification_required"] = True
    payload["clarification_question"] = None
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "invalid_clarification" in codes(result, ERROR)

    payload = base_payload()
    payload["clarification_question"] = "Which market did you mean?"
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "unexpected_clarification_question" in codes(result, ERROR)


def test_missing_required_field(store):
    payload = base_payload()
    del payload["source_quotes"]
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "missing_field" in codes(result, ERROR)


def test_malformed_types_are_reported_without_crashing(store):
    payload = base_payload()
    payload["include_locations"] = "New York City"
    payload["secondary_constraint"] = {
        "metric": "kit_request_rejection_rate",
        "operator": ["<="],
        "limit": 8,
    }
    result = validate_interpretation(payload, store=store, source_text=SOURCE)
    assert not result.ok
    assert "invalid_type" in codes(result, ERROR)
