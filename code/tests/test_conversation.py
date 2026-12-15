
"""Tests for multi-turn conversation state, routing and follow-up answers.

No Gemini/API call is made: the interpretation model is always a fake client,
and follow-up tests replace the pipeline functions with ones that fail if
called.
"""

from __future__ import annotations

import argparse
import json
from decimal import Decimal

import pytest

from orchestrate.nl import conversation
from orchestrate.nl import service as tester
from orchestrate.nl.discovery import discover_context
from orchestrate.nl.explainer import answer_followup
from orchestrate.nl.presenter import present_turn
from orchestrate.nl.validator import NormalizedRequest

FIRST = (
    "IKEA has a $500 budget for New York City. Recommend the best placement "
    "and a creative improvement."
)
FOLLOW_UP = (
    "Can you explain why the remaining $380 cannot be spent? "
    "What would need to change before we could allocate it?"
)


class FakeUsage:
    prompt_token_count = 5
    candidates_token_count = 3
    total_token_count = 8
    thoughts_token_count = 0


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = FakeUsage()


class FakeModels:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def generate_content(self, *, model, contents, config):
        self.calls += 1
        return FakeResponse(self.text)


class FakeClient:
    def __init__(self, text: str) -> None:
        self.models = FakeModels(text)


def make_args(source: str = "scored") -> argparse.Namespace:
    return argparse.Namespace(source=source, model=None, explain=False)


def find_case(store, case_id: str):
    return store.requests.find(case_id) or store.sample_requests.find(case_id)


def payload_for(
    store,
    case_id: str,
    *,
    budget: str,
    locations: list[str],
    quotes: list[str],
    creative: bool = True,
) -> dict:
    request = find_case(store, case_id)
    return {
        "campaign_id": request.campaign_id,
        "reference_case_id": case_id,
        "budget_usd": budget,
        "include_locations": locations,
        "exclude_locations": [],
        "objective": request.objective,
        "success_event": request.success_event,
        "secondary_constraint": {
            "metric": request.secondary_metric,
            "operator": request.secondary_operator,
            "limit": request.secondary_limit_pct,
        },
        "creative_requested": creative,
        "comparison_requested": creative,
        "clarification_required": False,
        "clarification_question": None,
        "assumptions": [],
        "source_quotes": quotes,
    }


def build_state(store, text: str, *, source: str = "scored", previous=None):
    discovery = discover_context(text, store, source=source)
    assert discovery.case_id is not None, discovery.clarification
    payload = payload_for(
        store,
        discovery.case_id,
        budget="500",
        locations=list(discovery.locations),
        quotes=[discovery.locations[0]] if discovery.locations else [],
    )
    client = FakeClient(json.dumps(payload))
    state = tester.build_conversation_state(
        store, make_args(source), text, previous, client=client
    )
    assert state is not None
    return state


# 1
def test_initial_request_creates_state(store):
    state = build_state(store, FIRST)
    assert state.discovery.campaign_id == "campaign_01"
    assert state.source == "scored"
    assert state.facts["allocations"][0]["ad_id"]
    assert state.facts["unallocated_budget_usd"] == "380"
    assert state.last_user_message == FIRST


# 2
def test_evidence_request_is_a_follow_up(store):
    state = build_state(store, FIRST)

    for message in (
        "Show me the evidence.",
        "Show me the supporting records.",
        "What evidence supports this recommendation?",
    ):
        assert (
            conversation.classify_message(message, state, store=store)
            == conversation.FOLLOW_UP
        )


# 3
def test_follow_up_answers_from_stored_facts(store):
    state = build_state(store, FIRST)
    answer = answer_followup(state.facts, FOLLOW_UP)
    assert "$500" in answer
    assert "$120" in answer
    assert "$380" in answer
    assert "placement cap was already used" in answer
    assert "What would need to change" in answer
    assert "underperform" not in answer.lower()


# 4 + 5
def test_follow_up_calls_nothing_and_keeps_the_previous_row(store, monkeypatch):
    state = build_state(store, FIRST)
    previous_row = state.row

    def must_not_be_called(*args, **kwargs):
        raise AssertionError("a pipeline function was called for a follow-up")

    for name in ("discover_context", "interpret_request", "adapt_case", "execute_plan"):
        monkeypatch.setattr(tester, name, must_not_be_called)

    turn = tester.converse_turn(store, make_args(), FOLLOW_UP, state)
    assert turn.kind == conversation.FOLLOW_UP
    assert turn.state is state
    assert turn.state.row == previous_row
    assert "$380" in turn.message


# 6
def test_different_named_brand_resets_state(store):
    state = build_state(store, FIRST)
    text = "Actually, Target wants a plan for Chicago."
    assert (
        conversation.classify_message(text, state, store=store)
        == conversation.CHANGE_REQUEST
    )

    discovery = discover_context(text, store)
    payload = payload_for(
        store,
        discovery.case_id,
        budget="300",
        locations=list(discovery.locations),
        quotes=list(discovery.locations),
    )
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    assert turn.state is not None
    assert turn.state.discovery.campaign_id == "campaign_02"
    assert turn.state.discovery.campaign_id != state.discovery.campaign_id
    assert turn.state.discovery.case_id != state.discovery.case_id


# 7 + 9
def test_new_budget_does_not_inherit_the_old_budget_or_market(store):
    state = build_state(store, FIRST)
    text = "Same campaign, but use a $200 budget."
    assert conversation.same_campaign_requested(text)

    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    assert discovery.campaign_id == state.discovery.campaign_id
    assert discovery.locations == ()

    payload = payload_for(
        store,
        discovery.case_id,
        budget="200",
        locations=[],
        quotes=["$200"],
    )
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    assert turn.state is not None
    assert turn.state.plan.budget_usd == Decimal("200")
    assert turn.state.facts["case"]["budget_usd"] == "200"
    # No old market restriction was carried: all case scopes remain.
    assert len(turn.state.bundle.scopes) == len(
        store.bundle(turn.state.discovery.case_id).scopes
    )


# 7A
def test_explicit_same_market_instruction_preserves_previous_market(store):
    state = build_state(store, FIRST)

    text = (
        "Use an approved planning budget of $200 for this campaign. "
        "Keep the same campaign, market, and guardrails."
    )

    assert conversation.same_campaign_requested(text)
    assert (
        conversation.classify_message(text, state, store=store)
        == conversation.CHANGE_REQUEST
    )

    payload = payload_for(
        store,
        state.discovery.case_id,
        budget="200",
        locations=["New York City"],
        quotes=["$200"],
    )

    turn = tester.converse_turn(
        store,
        make_args(),
        text,
        state,
        client=FakeClient(json.dumps(payload)),
    )

    assert turn.state is not None
    assert turn.state.discovery.campaign_id == state.discovery.campaign_id
    assert turn.state.discovery.locations == ("New York City",)
    assert turn.state.plan.budget_usd == Decimal("200")

    # The new plan must remain restricted to the original market.
    markets = {scope.region for scope in turn.state.bundle.scopes}
    assert markets == {"New York City"}


@pytest.mark.parametrize(
    "text",
    (
        "Keep the same campaign, market, and guardrails.",
        "Same campaign and market, but change the budget.",
        "Use an approved planning budget of $200 for this campaign. "
        "Keep the same campaign, market, and guardrails.",
    ),
)
def test_same_market_phrases_are_recognized(text):
    assert conversation.same_market_requested(text)


@pytest.mark.parametrize(
    "text",
    (
        "Use the same creative to market the product.",
        "Keep the same tone when you market this.",
        "Keep the same market share target.",
        "Keep the same campaign but not the market.",
        "Same campaign but a different market.",
        "Same campaign but another market.",
        "Same campaign, market TBD.",
    ),
)
def test_non_retention_phrases_are_rejected(text):
    assert not conversation.same_market_requested(text)


def test_explicit_market_overrides_a_same_market_request(store):
    state = build_state(store, FIRST)
    text = "Keep the same market, but focus on Chicago instead."
    # The phrase is a retention request, but an explicitly named market wins.
    assert conversation.same_market_requested(text)
    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    assert discovery.locations == ("Chicago",)


# 8
def test_new_market_does_not_inherit_the_old_market(store):
    state = build_state(store, FIRST)
    text = "Same campaign, but focus on Chicago instead."
    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    assert discovery.locations == ("Chicago",)

    payload = payload_for(
        store,
        discovery.case_id,
        budget="500",
        locations=["Chicago"],
        quotes=["Chicago"],
    )
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    assert turn.state is not None
    markets = {scope.region for scope in turn.state.bundle.scopes}
    assert "New York City" not in markets
    assert "Chicago" in markets


# 10
def test_ambiguous_message_asks_and_keeps_state(store):
    state = build_state(store, FIRST)
    turn = tester.converse_turn(store, make_args(), "Can you do better?", state)
    assert turn.kind == conversation.AMBIGUOUS
    assert turn.state is state
    assert "explanation" in turn.message and "new plan" in turn.message


# 11
def test_failed_new_request_clears_stale_state(store):
    state = build_state(store, FIRST)
    turn = tester.converse_turn(
        store, make_args(), "campaign_99 wants a plan.", state
    )
    assert turn.kind == conversation.CHANGE_REQUEST
    assert turn.state is None


# 12
def test_source_separation_in_conversation(store):
    state = build_state(store, FIRST, source="sample")
    assert state.discovery.case_id == "case_02"
    assert state.source == "sample"

    turn = tester.converse_turn(
        store, make_args("sample"), "IKEA case_50 in New York", state
    )
    assert turn.state is None


# 12
def test_new_market_question_is_never_a_follow_up(store):
    state = build_state(store, FIRST)  # restricted to New York City
    assert (
        conversation.classify_message("What about Chicago?", state, store=store)
        == conversation.CHANGE_REQUEST
    )
    assert (
        conversation.classify_message(
            "Could we advertise in Chicago instead?", state, store=store
        )
        == conversation.CHANGE_REQUEST
    )


# 13
def test_same_market_question_stays_a_follow_up(store):
    state = build_state(store, FIRST)  # restricted to New York City
    assert (
        conversation.classify_message(
            "Why is the New York City cap exhausted?", state, store=store
        )
        == conversation.FOLLOW_UP
    )


# 14
def test_budget_hypothetical_is_not_a_follow_up(store):
    state = build_state(store, FIRST)
    kind = conversation.classify_message(
        "What would happen if we increased the budget?", state, store=store
    )
    assert kind in (conversation.CHANGE_REQUEST, conversation.AMBIGUOUS)


# 15
def test_new_market_request_does_not_reuse_the_old_restriction(store):
    state = build_state(store, FIRST)
    turn = tester.converse_turn(store, make_args(), "What about Chicago?", state)
    assert turn.kind == conversation.CHANGE_REQUEST
    # The market continuation reuses the campaign identity, never the old
    # market restriction: the new turn is Chicago-only.
    assert turn.state is not None
    assert turn.state.discovery.campaign_id == "campaign_01"
    assert turn.state.discovery.locations == ("Chicago",)
    assert "New York City" not in {
        scope.region for scope in turn.state.bundle.scopes
    }


# 17
@pytest.mark.parametrize(
    "text",
    ["What about Chicago instead?", "Try Chicago.", "Can we target Chicago?"],
)
def test_market_continuation_reuses_campaign_identity_only(store, text):
    state = build_state(store, FIRST)  # New York City, $500
    assert conversation.market_continuation_requested(text, state, store=store)
    assert (
        conversation.classify_message(text, state, store=store)
        == conversation.CHANGE_REQUEST
    )

    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    assert discovery.campaign_id == "campaign_01"

    payload = payload_for(
        store,
        discovery.case_id,
        budget="250",
        locations=["Chicago"],
        quotes=["Chicago"],
    )
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    assert turn.state is not None
    assert turn.state.discovery.campaign_id == "campaign_01"
    # Neither the old budget nor the old market restriction was carried.
    assert turn.state.plan.budget_usd == Decimal("250")
    assert "New York City" not in {
        scope.region for scope in turn.state.bundle.scopes
    }


# 18
def test_explicit_new_brand_wins_over_continuation(store):
    state = build_state(store, FIRST)
    text = "Target wants Chicago instead."
    assert not conversation.market_continuation_requested(text, state, store=store)

    discovery = discover_context(text, store)
    assert discovery.campaign_id == "campaign_02"
    payload = payload_for(
        store,
        discovery.case_id,
        budget="300",
        locations=["Chicago"],
        quotes=["Chicago"],
    )
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    assert turn.state is not None
    assert turn.state.discovery.campaign_id == "campaign_02"
    assert turn.state.discovery.campaign_id != state.discovery.campaign_id


# 19
def test_comparative_phrase_requests_continuation(store):
    state = build_state(store, FIRST)
    text = "Consider Chicago rather than New York."
    assert conversation.market_continuation_requested(text, state, store=store)
    assert (
        conversation.classify_message(text, state, store=store)
        == conversation.CHANGE_REQUEST
    )
    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    assert discovery.campaign_id == "campaign_01"
    # Two markets are named, so discovery asks instead of guessing.
    assert discovery.clarification is not None


# 16
def test_follow_up_answer_has_no_internal_ids(store):
    state = build_state(store, FIRST)
    answer = answer_followup(state.facts, FOLLOW_UP)
    for prefix in (
        "case_",
        "scope_",
        "delivery_",
        "outcome-report_",
        "secondary-report_",
        "video-segment_",
        "ad-limit_",
        "ab-test_",
    ):
        assert prefix not in answer


CREATIVE_FOLLOW_UPS = (
    "What changed?",
    "What changed in the new advertisement?",
    "Show me the original and proposed copy.",
    "Can I see both versions?",
    "Will the new copy perform better?",
    "Why is this version better?",
    "Explain the rewrite.",
    "What was the original?",
    "Tell me more about the creative.",
)

LAST_REFERENCES = (
    "last",
    "last result",
    "previous recommendation",
    "that recommendation",
    "the previous plan",
    "what you just suggested",
    "explain that again",
)


@pytest.mark.parametrize("message", CREATIVE_FOLLOW_UPS)
def test_creative_follow_ups_are_not_ambiguous(store, message):
    state = build_state(store, FIRST)
    assert (
        conversation.classify_message(message, state, store=store)
        == conversation.FOLLOW_UP
    )
    turn = tester.converse_turn(store, make_args(), message, state)
    assert turn.kind == conversation.FOLLOW_UP
    assert "Do you want an explanation" not in (turn.message or "")


@pytest.mark.parametrize("message", LAST_REFERENCES)
def test_last_result_references_are_follow_ups(store, message):
    state = build_state(store, FIRST)
    assert (
        conversation.classify_message(message, state, store=store)
        == conversation.FOLLOW_UP
    )
    turn = tester.converse_turn(store, make_args(), message, state)
    assert turn.kind == conversation.FOLLOW_UP
    assert "Do you want an explanation" not in (turn.message or "")


@pytest.mark.parametrize(
    ("message", "expected"),
    (
        ("What changed in the new advertisement?", "speaks directly"),
        ("Show me the original and proposed copy.", "Original:"),
        ("last", "Last time"),
        ("last result", "Last time"),
        ("Will the new copy perform better?", "experiment"),
    ),
)
def test_previously_failing_messages_route_correctly(store, message, expected):
    state = build_state(store, FIRST)
    turn = tester.converse_turn(store, make_args(), message, state)
    assert expected in (turn.message or "")


def test_follow_up_after_market_switch_keeps_markets_separate(store):
    state = build_state(store, FIRST)  # New York City, with a creative
    text = "What about Chicago instead?"
    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    payload = payload_for(
        store,
        discovery.case_id,
        budget="500",
        locations=["Chicago"],
        quotes=["Chicago"],
        creative=False,
    )
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    chicago = turn.state
    assert chicago is not None
    assert chicago.discovery.locations == ("Chicago",)

    budget_answer = tester.answer_followup(
        chicago.facts,
        "Why is the remaining budget unused?",
        references=chicago.references,
    )
    assert "New York City" not in budget_answer

    creative_answer = tester.answer_followup(
        chicago.facts,
        "What changed in the new advertisement?",
        references=chicago.references,
    )
    assert "New York City" in creative_answer
    assert "For New York City" in creative_answer

    chicago_creative = tester.answer_followup(
        chicago.facts,
        "Does the same creative work in Chicago?",
        references=chicago.references,
    )
    assert "Chicago" in chicago_creative
    assert "New York City" in chicago_creative


def test_follow_up_does_not_run_discovery(store, monkeypatch):
    state = build_state(store, FIRST)

    def must_not_run(*args, **kwargs):
        raise AssertionError("discovery ran on a follow-up")

    monkeypatch.setattr(tester, "discover_context", must_not_run)
    turn = tester.converse_turn(store, make_args(), "last result", state)
    assert turn.kind == conversation.FOLLOW_UP


def test_follow_up_routing_needs_no_gemini(store, monkeypatch):
    state = build_state(store, FIRST)

    def must_not_run(*args, **kwargs):
        raise AssertionError("Gemini ran on a follow-up")

    monkeypatch.setattr(tester, "interpret_request", must_not_run)
    turn = tester.converse_turn(
        store, make_args(), "What changed in the new advertisement?", state
    )
    assert turn.kind == conversation.FOLLOW_UP


def test_follow_up_keeps_allocation_invariants(store):
    state = build_state(store, FIRST)
    before = state.row
    turn = tester.converse_turn(store, make_args(), "last result", state)
    assert turn.state is state
    assert turn.state.row == before
    assert turn.state.plan == state.plan


def switch_to_chicago(store, state, budget="500"):
    text = "What about Chicago instead? Keep the same performance requirements."
    discovery = discover_context(
        text, store, campaign_hint=state.discovery.campaign_id
    )
    request = store.requests.get(discovery.case_id)
    payload = payload_for(
        store,
        discovery.case_id,
        budget=budget,
        locations=["Chicago"],
        quotes=["Chicago"],
        creative=False,
    )
    turn = tester.converse_turn(
        store, make_args(), text, state, client=FakeClient(json.dumps(payload))
    )
    assert turn.state is not None
    return turn.state


def test_different_advertiser_does_not_inherit_the_campaign(store):
    from orchestrate.nl.conversation import new_advertiser_requested

    state = switch_to_chicago(store, build_state(store, FIRST))
    text = (
        "Now consider a different advertiser with a $300 budget in Boston. "
        "Recommend a suitable placement, but don't assume IKEA's requirements apply."
    )
    assert new_advertiser_requested(text)
    client = FakeClient("{}")
    turn = tester.converse_turn(store, make_args(), text, state, client=client)
    # The clarification is pending, but the previous recommendation is kept.
    assert turn.pending is not None
    assert turn.state is not None
    assert turn.state.row == state.row
    assert client.models.calls == 0


def test_pending_advertiser_clarification_then_chicago_limit_change(store):
    nyc = build_state(store, FIRST)
    chicago = switch_to_chicago(store, nyc)

    third = (
        "Now consider a different advertiser with a $300 budget in Boston. "
        "Recommend a suitable placement, but don't assume IKEA's requirements apply."
    )
    pending_turn = tester.converse_turn(
        store, make_args(), third, chicago, client=FakeClient("{}")
    )
    assert pending_turn.pending is not None
    assert pending_turn.state is not None
    assert pending_turn.state.discovery.case_id == chicago.discovery.case_id

    fourth = (
        "For the current Chicago recommendation, change the rejection-rate "
        "limit to 8%. Re-evaluate using this new limit. Do not silently retain "
        "the previous 12% limit."
    )
    turn = tester.converse_turn(store, make_args(), fourth, pending_turn.state)
    assert turn.state is not None
    assert turn.state.bundle.request.secondary_limit_pct == 8
    assert turn.state.discovery.case_id == chicago.discovery.case_id
    assert turn.state.pending_clarification == pending_turn.pending
    assert all(pair.secondary.limit == 8 for pair in turn.state.metrics.pairs)
    # The original Chicago decision stays immutable at 12%.
    assert chicago.bundle.request.secondary_limit_pct == 12
    assert chicago.row == pending_turn.state.row


def test_offline_current_chicago_reference(store, monkeypatch):
    state = switch_to_chicago(store, build_state(store, FIRST))

    def must_not_run(*args, **kwargs):
        raise AssertionError("discovery or Gemini ran for a stored-context question")

    monkeypatch.setattr(tester, "discover_context", must_not_run)
    monkeypatch.setattr(tester, "interpret_request", must_not_run)
    turn = tester.converse_turn(
        store, make_args(), "What is the current Chicago recommendation?", state
    )
    assert turn.kind == "follow_up"
    assert "Last time" in (turn.message or "")


def _pending_boston_turn(store):
    chicago = switch_to_chicago(store, build_state(store, FIRST))
    third = (
        "Now consider a different advertiser with a $300 budget in Boston. "
        "Recommend a suitable placement, but don't assume IKEA's requirements apply."
    )
    pending_turn = tester.converse_turn(
        store, make_args(), third, chicago, client=FakeClient("{}")
    )
    assert pending_turn.pending is not None
    assert pending_turn.state is not None
    return chicago, pending_turn


def test_pending_clarification_can_be_explained(store, monkeypatch):
    chicago, pending_turn = _pending_boston_turn(store)

    def must_not_run(*args, **kwargs):
        raise AssertionError("discovery or Gemini ran for a pending-question explanation")

    monkeypatch.setattr(tester, "discover_context", must_not_run)
    monkeypatch.setattr(tester, "interpret_request", must_not_run)

    turn = tester.converse_turn(
        store,
        make_args(),
        "Can you remind me what you were asking about the Boston campaign?",
        pending_turn.state,
    )
    assert turn.kind == conversation.FOLLOW_UP
    assert pending_turn.pending in (turn.message or "")
    assert "Boston" in (turn.message or "")
    assert "don't want to assume" in (turn.message or "")
    # The Chicago recommendation and the pending question are preserved, and
    # Boston's $300 never reaches the active plan.
    assert turn.state is pending_turn.state
    assert turn.state.row == chicago.row
    assert turn.state.pending_clarification == pending_turn.pending
    assert turn.state.plan.budget_usd == chicago.plan.budget_usd


def test_answer_to_pending_clarification_resumes_the_workflow(store):
    _, pending_turn = _pending_boston_turn(store)
    answer = "Use Starbucks for the Boston request with a $300 budget."
    discovery = discover_context(answer, store)
    payload = payload_for(
        store,
        discovery.case_id,
        budget="300",
        locations=["Boston"],
        quotes=["Boston"],
    )
    turn = tester.converse_turn(
        store,
        make_args(),
        answer,
        pending_turn.state,
        client=FakeClient(json.dumps(payload)),
    )
    assert turn.state is not None
    assert turn.state.discovery.campaign_id == "campaign_03"
    assert turn.state.pending_clarification is None


def test_explicit_guardrail_limit_is_preserved(store, monkeypatch):
    from decimal import Decimal

    from orchestrate.nl.offline import offline_interpretation

    chicago = switch_to_chicago(store, build_state(store, FIRST))
    assert chicago.bundle.request.secondary_limit_pct == 12

    # Interpretation preserves the explicit limit.
    payload = offline_interpretation(store, chicago.discovery, "set the limit to 8%")
    assert payload["secondary_constraint"]["limit"] == 8

    text = (
        "For the current Chicago recommendation, change the rejection-rate "
        "limit to 8%. Re-evaluate using this new limit. Do not silently retain "
        "the previous 12% limit."
    )
    assert conversation.is_constraint_change(text)
    assert conversation.requested_guardrail_limit(text) == Decimal("8")

    def must_not_run(*args, **kwargs):
        raise AssertionError("discovery or Gemini ran for a limit change")

    monkeypatch.setattr(tester, "discover_context", must_not_run)
    monkeypatch.setattr(tester, "interpret_request", must_not_run)

    turn = tester.converse_turn(store, make_args(), text, chicago)
    assert turn.state is not None
    assert turn.state.bundle.request.secondary_limit_pct == 8
    assert turn.state.normalized.secondary_constraint[2] == Decimal("8")
    assert all(pair.secondary.limit == 8 for pair in turn.state.metrics.pairs)
    # The earlier decision record is untouched.
    assert chicago.bundle.request.secondary_limit_pct == 12


def test_mocked_gemini_limit_is_preserved_through_the_adapter(store):
    from decimal import Decimal

    from orchestrate.nl.adapter import adapt_case

    bundle = store.bundle("case_274")
    normalized = NormalizedRequest(
        campaign_id="campaign_01",
        reference_case_id="case_274",
        budget_usd=Decimal("500"),
        include_scope_ids=(),
        exclude_scope_ids=(),
        objective=None,
        success_event=None,
        secondary_constraint=(
            bundle.request.secondary_metric,
            bundle.request.secondary_operator,
            Decimal("8"),
        ),
        creative_requested=False,
        comparison_requested=False,
    )
    adaptation = adapt_case(bundle, normalized)
    assert adaptation.bundle.request.secondary_limit_pct == 8


def test_limit_change_failure_explains_the_guardrail(store):
    chicago = switch_to_chicago(store, build_state(store, FIRST), budget=None)
    before_row = chicago.row
    before_metrics = chicago.metrics
    before_plan = chicago.plan

    text = "For the current Chicago recommendation, change the limit to 8%."
    turn = tester.converse_turn(store, make_args(), text, chicago)
    assert turn.state is not None
    assert turn.state.plan.allocations == ()

    facts = turn.state.facts
    failing = next(
        item for item in facts["metrics"] if item["guardrail_passes"] is False
    )
    message = present_turn(turn.state, text)
    assert f"{failing['guardrail_value_pct']}%" in message
    assert "8%" in message
    assert "no longer qualifies" in message
    assert "$0" in message
    assert f"${facts['case']['budget_usd']}" in message
    assert "earlier decision at 12% is unchanged" in message
    assert "I'd put" not in message

    # Presentation never mutates the earlier decision record.
    assert chicago.row == before_row
    assert chicago.metrics == before_metrics
    assert chicago.plan == before_plan


def test_limit_change_that_passes_keeps_an_allocation(store):
    chicago = switch_to_chicago(store, build_state(store, FIRST), budget=None)
    text = "For the current Chicago recommendation, change the limit to 99%."
    turn = tester.converse_turn(store, make_args(), text, chicago)
    assert turn.state is not None
    assert turn.state.plan.allocations
    message = present_turn(turn.state, text)
    assert "I wouldn't commit money today" not in message
    assert "passes the updated guardrail" in message
    assert "approved budget" in message
    assert "I'd put" not in message


@pytest.mark.parametrize(
    "message",
    [
        "I want a completely new Nike running shoe campaign.",
        "Launch a new campaign for Adidas.",
        "Create a brand-new campaign from scratch.",
        "I need an entirely new winter fashion campaign.",
        "This is a completely new campaign, not an existing one.",
        "Launch a completely new Nike running shoe campaign in New York City.",
    ],
)
def test_new_campaign_requested_with_descriptive_words(message):
    assert conversation.new_campaign_requested(message)


def test_existing_campaign_request_is_not_a_new_campaign():
    assert not conversation.new_campaign_requested(
        "Help me optimize the existing Nike campaign."
    )
