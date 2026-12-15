"""Tests for human-readable references and creative-copy integration."""

from __future__ import annotations

import argparse
import json

from orchestrate.nl import service as tester
from orchestrate.nl.discovery import discover_context
from orchestrate.nl.explainer import ExplanationResult
from orchestrate.nl.presenter import present_followup, present_turn
from orchestrate.nl.references import brief_support, build_references, describe_ad

FIRST = (
    "IKEA has a $500 budget for New York City. Recommend the best placement "
    "and a creative improvement."
)

FAMILIES = (
    "ad_",
    "campaign_",
    "scope_",
    "delivery_",
    "case_",
    "outcome-report_",
    "secondary-report_",
    "video-segment_",
    "ad-limit_",
    "ab-test_",
)


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = None


class FakeModels:
    def __init__(self, text: str) -> None:
        self.text = text

    def generate_content(self, *, model, contents, config):
        return FakeResponse(self.text)


class FakeClient:
    def __init__(self, text: str) -> None:
        self.models = FakeModels(text)


def make_args(**overrides) -> argparse.Namespace:
    base = dict(
        source="scored", model=None, explain=False, verbose=False, show_usage=False
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def build_state(store):
    discovery = discover_context(FIRST, store)
    request = store.requests.get(discovery.case_id)
    payload = {
        "campaign_id": request.campaign_id,
        "reference_case_id": request.case_id,
        "budget_usd": "500",
        "include_locations": list(discovery.locations),
        "exclude_locations": [],
        "objective": request.objective,
        "success_event": request.success_event,
        "secondary_constraint": {
            "metric": request.secondary_metric,
            "operator": request.secondary_operator,
            "limit": request.secondary_limit_pct,
        },
        "creative_requested": True,
        "comparison_requested": True,
        "clarification_required": False,
        "clarification_question": None,
        "assumptions": [],
        "source_quotes": list(discovery.locations),
    }
    state = tester.build_conversation_state(
        store, make_args(), FIRST, None, client=FakeClient(json.dumps(payload))
    )
    assert state is not None
    return state


def families(text: str) -> set[str]:
    return {family for family in FAMILIES if family in text}


# 15-19
def test_no_internal_ids_in_initial_presentation(store):
    state = build_state(store)
    text = present_turn(state, FIRST)
    assert families(text) == set()
    assert "IKEA" in text


# 15-19
def test_no_internal_ids_in_follow_up(store):
    state = build_state(store)
    text = present_followup(
        state.facts,
        "Why is the remaining $380 unused?",
        references=state.references,
    )
    assert families(text) == set()
    assert "$380" in text


# 20
def test_descriptions_reflect_actual_records(store):
    bundle = store.bundle("case_274")
    references = build_references(bundle)
    assert "IKEA" in references.resolve("ad_01")
    assert references.resolve("scope_1202") == "New York City placement"
    assert references.resolve("campaign_01") == "IKEA campaign"
    assert "historical case" in references.resolve("case_274")


# 21
def test_indistinguishable_ads_get_identical_neutral_descriptions(store):
    bundle = store.bundle("case_274")
    ads = {ad.ad_id: ad for ad in bundle.client_ads}
    assert ads["ad_03"].ad_copy == ads["ad_04"].ad_copy
    assert describe_ad(ads["ad_03"]) == describe_ad(ads["ad_04"])


# 22
def test_model_prose_is_sanitized_before_display(store, monkeypatch, capsys):
    state = build_state(store)
    monkeypatch.setattr(
        tester,
        "explain_with_gemini",
        lambda *a, **k: ExplanationResult(
            "Fund ad_01 in scope_1202 for case_274.", "gemini"
        ),
    )
    tester.present_state(state, make_args(explain=True))
    output = capsys.readouterr().out
    assert families(output) == set()


# 23
def test_deterministic_fallback_cannot_expose_ids(store):
    state = build_state(store)
    text = present_followup(
        state.facts, "Which ad was funded?", references=state.references
    )
    assert families(text) == set()


# 24
def test_internal_ids_remain_in_decision_records(store):
    state = build_state(store)
    assert state.bundle.scopes[0].scope_id.startswith("scope_")
    assert state.row.allocations[0].pair.ad_id.startswith("ad_")
    assert state.facts["allocations"][0]["ad_id"].startswith("ad_")


# 25-26
def test_creative_display_is_minimal(store):
    state = build_state(store)
    assert state.row.creative_recommendations
    recommendation = state.row.creative_recommendations[0]
    assert recommendation.proposed_change
    text = present_turn(state, FIRST)
    assert "Suggested ad copy" in text
    assert recommendation.proposed_change in text
    assert text.count("Performance has not yet been verified.") == 1
    assert "Original:" not in text
    assert "What changed:" not in text
    assert "Suggested test:" not in text
    assert "Uses only the facts" not in text
    assert "Keeps the same call to action" not in text
    assert "tokens" not in text


def test_comparison_request_shows_original_and_proposed(store):
    state = build_state(store)
    text = present_turn(
        state, FIRST + " Compare the original and the proposed copy."
    )
    assert "Original:" in text
    assert "Proposed:" in text
    assert "speaks directly" in text or "more naturally" in text
    assert "It adds" not in text
    assert "It drops" not in text
    assert "Length goes" not in text


def test_follow_up_what_changed(store):
    state = build_state(store)
    answer = present_followup(
        state.facts, "What changed?", references=state.references
    )
    assert "speaks directly" in answer or "more naturally" in answer
    assert "It adds" not in answer
    assert "It drops" not in answer
    assert "Suggested test:" not in answer


def test_follow_up_shows_original_and_proposed(store):
    state = build_state(store)
    answer = present_followup(
        state.facts,
        "Show me the original and proposed copy",
        references=state.references,
    )
    assert "Original:" in answer
    assert "Proposed:" in answer


def test_follow_up_performance_question(store):
    state = build_state(store)
    answer = present_followup(
        state.facts,
        "Will the new copy perform better?",
        references=state.references,
    )
    assert "experiment" in answer.lower()
    assert "A/B" in answer
    assert "can't know" in answer.lower()


def test_short_ad_description_is_concise(store):
    references = build_references(store.bundle("case_274"))
    short = references.resolve_short("ad_01")
    assert short.startswith("IKEA")
    assert short.endswith(" ad")
    assert len(short) < 80
    assert "CTA" not in short


def test_initial_response_does_not_repeat_provenance(store):
    state = build_state(store)  # explicit $500
    text = present_turn(state, FIRST)
    assert "You asked for" not in text
    assert "historical case used" not in text
    assert len(text.split()) <= 180


def test_follow_up_does_not_repeat_the_whole_plan(store):
    state = build_state(store)
    answer = present_followup(
        state.facts,
        "Why is the remaining $380 unused?",
        references=state.references,
    )
    assert "I'd put" not in answer
    assert len(answer.split()) < 120


# 27
def test_allocation_and_metrics_are_unchanged_by_creative_generation(store):
    bundle = store.bundle("case_274")
    metrics, plan, row = tester.execute_plan(store, bundle)
    metrics2, plan2, row2 = tester.execute_plan(
        store, bundle, creative_requested=True, user_text=FIRST
    )
    assert plan2.allocations == plan.allocations
    assert plan2.unallocated_usd == plan.unallocated_usd
    assert metrics2.pairs == metrics.pairs
    assert row2.allocations == row.allocations
    assert row2.decision_metrics == row.decision_metrics
    assert row2.creative_recommendations != row.creative_recommendations


# 28
def test_follow_up_keeps_the_existing_context(store):
    state = build_state(store)
    turn = tester.converse_turn(
        store, make_args(), "Why is the remaining $380 unused?", state
    )
    assert turn.state is state
    assert turn.kind == "follow_up"


# 29
def test_grounding_safeguard_is_still_strict(store):
    from orchestrate.nl.explainer import validate_explanation

    facts = build_state(store).facts
    response = {
        "recommendation": {
            "text": "Fund ad_01 with $999.",
            "fact_keys": ["allocations[0].amount_usd"],
        },
        "selected_reasons": [
            {"text": "It is the best.", "fact_keys": ["allocations[0].ad_id"]}
        ],
        "alternatives": [],
        "budget": {"text": "The budget is fine.", "fact_keys": ["unallocated_budget_usd"]},
        "creative": {"text": "Keep it.", "fact_keys": ["creative[0].element"]},
        "limitations": {"text": "None.", "fact_keys": ["case.reporting_cutoff"]},
        "next_action": {"text": "Proceed.", "fact_keys": ["unallocated_budget_usd"]},
    }
    problems = validate_explanation(response, facts)
    assert any("999" in problem for problem in problems)


def switch_to_chicago(store, state):
    text = "What about Chicago instead?"
    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    request = store.requests.get(discovery.case_id)
    payload = {
        "campaign_id": request.campaign_id,
        "reference_case_id": request.case_id,
        "budget_usd": "500",
        "include_locations": ["Chicago"],
        "exclude_locations": [],
        "objective": request.objective,
        "success_event": request.success_event,
        "secondary_constraint": {
            "metric": request.secondary_metric,
            "operator": request.secondary_operator,
            "limit": request.secondary_limit_pct,
        },
        "creative_requested": False,
        "comparison_requested": False,
        "clarification_required": False,
        "clarification_question": None,
        "assumptions": [],
        "source_quotes": ["Chicago"],
    }
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    assert turn.state is not None
    return turn.state


def test_creative_change_explanation_is_semantic(store):
    state = build_state(store)
    answer = present_followup(
        state.facts, "What changed?", references=state.references
    )
    assert "speaks directly" in answer or "more naturally" in answer
    assert "persuasive" not in answer.lower()
    assert "perform better" not in answer.lower()


def test_chicago_creative_supported_by_shared_brief(store):
    chicago = switch_to_chicago(store, build_state(store))
    answer = present_followup(
        chicago.facts,
        "Does the same creative work in Chicago?",
        references=chicago.references,
    )
    assert "grounded in the brief for Chicago" in answer
    assert "no Chicago performance evidence" in answer
    assert "New York City" in answer


def test_chicago_creative_not_supported_by_unrelated_message(store):
    brief = store.bundle("case_274").brief
    support = brief_support(
        brief, "Chicago", "Get 50% off your first coffee order today"
    )
    assert support["market_supported"] is True
    assert support["creative_supported"] is False

    chicago = switch_to_chicago(store, build_state(store))
    facts = dict(chicago.facts, brief_support=support)
    answer = present_followup(
        facts,
        "Does the same creative work in Chicago?",
        references=chicago.references,
    )
    assert "not covered by the brief" in answer


def test_no_nyc_performance_evidence_in_chicago_creative(store):
    chicago = switch_to_chicago(store, build_state(store))
    answer = present_followup(
        chicago.facts,
        "Does the same creative work in Chicago?",
        references=chicago.references,
    )
    for token in ("6.30", "9.09", "$120"):
        assert token not in answer


def test_budget_follow_up_is_concise(store):
    state = build_state(store)
    answer = present_followup(
        state.facts,
        "Why is the remaining $380 unused?",
        references=state.references,
    )
    assert "$380" in answer
    assert "$120" in answer
    assert "placement cap was already used" in answer
    assert "What would need to change" in answer
    assert "I'd put" not in answer
    assert len(answer.split()) < 80


def test_placement_question_does_not_explain_unused_budget(store):
    state = build_state(store)
    answer = present_followup(
        state.facts,
        "Why did you choose this placement?",
        references=state.references,
    )
    assert "cost per outcome" in answer
    assert "unallocated" not in answer.lower()
    assert "$380" not in answer


def test_chicago_creative_follow_up_is_concise(store):
    chicago = switch_to_chicago(store, build_state(store))
    answer = present_followup(
        chicago.facts,
        "Would the same creative work for Chicago?",
        references=chicago.references,
    )
    assert "grounded in the brief for Chicago" in answer
    assert "no Chicago performance evidence" in answer
    assert "Previously generated copy" in answer
    assert "not optimized or tested for Chicago" in answer
    assert len(answer) < 500
    for token in ("6.30", "9.09", "$120"):
        assert token not in answer
