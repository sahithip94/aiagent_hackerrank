"""Tests for the conversational presentation layer and diagnostics."""

from __future__ import annotations

import argparse
import json

from orchestrate.nl import service as tester
from orchestrate.nl.discovery import discover_context
from orchestrate.nl.explainer import ExplanationResult
from orchestrate.nl.gemini import TokenUsage
from orchestrate.nl.presenter import (
    describe_context,
    humanize_metric,
    present_followup,
    present_turn,
)

FIRST = (
    "IKEA has a $500 budget for New York City. Recommend the best placement "
    "and a creative improvement."
)
NO_BUDGET = (
    "IKEA wants a plan for New York City. Recommend a placement and a "
    "creative improvement."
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
        source="scored",
        model=None,
        explain=False,
        verbose=False,
        show_usage=False,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def payload_for(
    store,
    case_id: str,
    *,
    budget: str | None,
    locations: list[str],
    quotes: list[str],
    secondary: bool = True,
) -> dict:
    request = store.requests.find(case_id) or store.sample_requests.find(case_id)
    return {
        "campaign_id": request.campaign_id,
        "reference_case_id": case_id,
        "budget_usd": budget,
        "include_locations": locations,
        "exclude_locations": [],
        "objective": request.objective,
        "success_event": request.success_event,
        "secondary_constraint": (
            {
                "metric": request.secondary_metric,
                "operator": request.secondary_operator,
                "limit": request.secondary_limit_pct,
            }
            if secondary
            else None
        ),
        "creative_requested": True,
        "comparison_requested": True,
        "clarification_required": False,
        "clarification_question": None,
        "assumptions": [],
        "source_quotes": quotes,
    }


def build_state(store, *, budget="500", secondary=True, text=FIRST):
    discovery = discover_context(text, store)
    payload = payload_for(
        store,
        discovery.case_id,
        budget=budget,
        locations=list(discovery.locations),
        quotes=list(discovery.locations),
        secondary=secondary,
    )
    state = tester.build_conversation_state(
        store, make_args(), text, None, client=FakeClient(json.dumps(payload))
    )
    assert state is not None
    return state


def test_initial_recommendation_reads_naturally(store):
    state = build_state(store)
    text = present_turn(state, FIRST)
    assert "I'd" in text
    assert "New York City" in text
    assert "$120" in text


def test_no_fixed_report_headings(store):
    state = build_state(store)
    text = present_turn(state, FIRST)
    for heading in (
        "Recommendation:",
        "Why selected:",
        "Alternatives:",
        "Budget:",
        "Creative idea:",
        "Limitations:",
        "Next action:",
    ):
        assert heading not in text


def test_budget_followup_is_concise_and_direct(store):
    state = build_state(store)
    answer = present_followup(state.facts, "Why is the remaining $380 unused?")
    assert "$380" in answer
    assert "cap" in answer.lower()
    assert "Creative" not in answer
    assert len(answer) < 700


def test_creative_followup_answers_only_the_creative_question(store):
    state = build_state(store)
    answer = present_followup(state.facts, "What about the creative?")
    assert "copy" in answer.lower() or "creative" in answer.lower()
    assert "$380" not in answer


def test_metric_names_are_humanized():
    assert humanize_metric("cost_per_outcome") == "cost per outcome"
    assert (
        humanize_metric("kit_eligibility_rejection_rate")
        == "kit eligibility rejection rate"
    )


def test_explicit_budget_is_distinguished_from_the_historical_one(store):
    state = build_state(store, budget="500")
    text = describe_context(state)
    assert "You asked for a $500 budget" in text
    assert "historical case used $120" in text


def test_inherited_guardrail_is_disclosed(store):
    state = build_state(store, secondary=False)
    text = describe_context(state)
    assert "12%" in text
    assert "most recent compatible historical case" in text


def test_new_market_historical_budget_is_disclosed(store):
    state = build_state(store, budget=None, text=NO_BUDGET)
    text = describe_context(state)
    assert "historical case" in text
    assert "You asked" not in text
    assert "$120" in text


def test_gemini_returning_120_without_a_user_budget_is_not_explicit(store):
    # The user said nothing about money; Gemini copies the case's $120.
    state = build_state(store, budget="120", text=NO_BUDGET)
    text = describe_context(state)
    assert "You asked" not in text
    assert "$120" in text
    assert "historical case" in text


def test_new_market_request_discloses_the_new_historical_budget(store):
    state = build_state(store)  # New York City, $500 explicit
    text = "What about Chicago instead?"
    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    case = store.requests.get(discovery.case_id)
    payload = payload_for(
        store,
        discovery.case_id,
        budget=str(case.budget_usd),
        locations=["Chicago"],
        quotes=["Chicago"],
    )
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    assert turn.state is not None
    context = describe_context(turn.state)
    assert "historical case" in context
    assert "You asked" not in context
    assert "$500" not in context  # the previous market's budget is not reused
    assert turn.state.plan.budget_usd == case.budget_usd


def test_follow_up_retains_budget_provenance(store):
    explicit = build_state(store)
    answer = present_followup(explicit.facts, "What about the budget?")
    assert "You asked for the $500 budget" in answer

    inherited = build_state(store, budget=None, text=NO_BUDGET)
    answer = present_followup(inherited.facts, "What about the budget?")

    assert "reference data only" in answer
    assert "not an approved planning budget" in answer
    assert "What budget would you like me to use" in answer
    assert "I'd put" not in answer
    assert "stays unallocated" not in answer


def test_token_counts_are_hidden_by_default(store, monkeypatch, capsys):
    state = build_state(store)
    monkeypatch.setattr(
        tester,
        "explain_with_gemini",
        lambda *a, **k: ExplanationResult(
            "Plain answer.", "gemini", TokenUsage(10, 5, 15)
        ),
    )
    tester.present_state(state, make_args(explain=True))
    captured = capsys.readouterr()
    assert "tokens" not in captured.err
    assert "Plain answer." in captured.out


def test_show_usage_displays_usage(store, monkeypatch, capsys):
    state = build_state(store)
    monkeypatch.setattr(
        tester,
        "explain_with_gemini",
        lambda *a, **k: ExplanationResult(
            "Plain answer.", "gemini", TokenUsage(10, 5, 15)
        ),
    )
    tester.present_state(state, make_args(explain=True, show_usage=True))
    captured = capsys.readouterr()
    assert "tokens: prompt=10 output=5 total=15" in captured.err


def test_internal_ids_absent_from_normal_prose(store):
    state = build_state(store)
    text = present_turn(state, FIRST) + "\n" + present_followup(
        state.facts, "Why is the remaining $380 unused?"
    )
    for prefix in INTERNAL_ID_PREFIXES:
        assert prefix not in text
