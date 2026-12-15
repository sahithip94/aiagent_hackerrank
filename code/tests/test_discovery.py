"""Offline tests for campaign/context discovery using the real dataset."""

from __future__ import annotations

import json
from decimal import Decimal

from orchestrate.nl import service as tester
from orchestrate.nl.adapter import AdaptedCase, adapt_case
from orchestrate.nl.discovery import discover_context, render_assumptions, render_context
from orchestrate.nl.validator import NormalizedRequest


class FakeUsage:
    prompt_token_count = 5
    candidates_token_count = 3
    total_token_count = 8
    thoughts_token_count = 0


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = FakeUsage()


class RecordingModels:
    def __init__(self, text: str | None = None) -> None:
        self.text = text
        self.calls = 0

    def generate_content(self, *, model, contents, config):
        self.calls += 1
        if self.text is None:
            raise AssertionError("Gemini must not be called")
        return FakeResponse(self.text)


class RecordingClient:
    def __init__(self, text: str | None = None) -> None:
        self.models = RecordingModels(text)


def campaign_cases(store, campaign_id: str, source: str = "scored"):
    repository = store.requests if source == "scored" else store.sample_requests
    return repository.for_campaign(campaign_id)


def cases_with_location(store, campaign_id: str, location: str, source: str = "scored"):
    return tuple(
        case
        for case in campaign_cases(store, campaign_id, source)
        if any(
            scope.eligible and (scope.region or scope.country) == location
            for scope in store.scopes.for_case(case.case_id)
        )
    )


def latest(cases):
    return sorted(cases, key=lambda case: (-case.as_of.toordinal(), case.case_id))[0]


def payload_for(store, case_id: str = "case_50", *, quotes) -> dict:
    request = store.requests.get(case_id)
    return {
        "campaign_id": request.campaign_id,
        "reference_case_id": case_id,
        "budget_usd": "150",
        "include_locations": ["New York City"],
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
        "source_quotes": quotes,
    }


# 1 + 11: normal IKEA/New York request selects the latest case without asking.
def test_ikea_new_york_selects_latest_without_asking_for_a_case_id(store):
    result = discover_context(
        "IKEA wants to spend $500 in New York. Find the best-performing ads, "
        "preserve the existing rejection-rate requirements and recommend a "
        "creative strategy.",
        store,
    )
    assert result.campaign_id == "campaign_01"
    assert result.locations == ("New York City",)
    assert result.clarification is None
    assert result.case_id is not None

    expected = latest(cases_with_location(store, "campaign_01", "New York City"))
    assert result.case_id == expected.case_id
    assert result.inherited_as_of == expected.as_of
    assert result.inherited_guardrail == (
        expected.secondary_metric,
        expected.secondary_operator,
        expected.secondary_limit_pct,
    )
    summary = render_assumptions(result)
    for internal in ("case_", "scope_", "delivery_"):
        assert internal not in summary


# 2: an explicit case ID wins over automatic selection.
def test_explicit_case_overrides_automatic_selection(store):
    automatic = discover_context("IKEA in New York", store)
    assert automatic.case_id != "case_88"
    explicit = discover_context("IKEA case_88 in New York", store)
    assert explicit.case_id == "case_88"
    assert explicit.clarification is None


# 3: location filtering happens before the latest-case choice.
def test_location_filtering_happens_before_selection(store):
    result = discover_context("IKEA in Chicago", store)
    matching = cases_with_location(store, "campaign_01", "Chicago")
    assert matching
    assert set(result.candidate_case_ids) == {case.case_id for case in matching}
    assert result.case_id == latest(matching).case_id
    assert any(
        scope.eligible and (scope.region or scope.country) == "Chicago"
        for scope in store.scopes.for_case(result.case_id)
    )


# 4: objective and guardrail hints narrow the candidates first.
def test_objective_filtering_happens_before_selection(store):
    result = discover_context(
        "Target wants to maximize confirmed outcomes", store
    )
    assert result.campaign_id == "campaign_02"
    assert result.case_id is not None
    assert store.requests.get(result.case_id).objective == "max_confirmed_outcomes"


def test_guardrail_filtering_happens_before_selection(store):
    result = discover_context(
        "campaign_04 wants to preserve the poster share limit", store
    )
    assert result.campaign_id == "campaign_04"
    assert result.case_id is not None
    assert result.inherited_guardrail is not None
    assert result.inherited_guardrail[0] == "approved_poster_share_of_qr_entries"


# 5: the selected case is the source of truth for the inherited guardrail.
def test_guardrail_is_inherited_from_the_selected_case(store):
    result = discover_context("IKEA in New York", store)
    selected = store.requests.get(result.case_id)
    campaign_guardrails = {
        (case.secondary_metric, case.secondary_operator, case.secondary_limit_pct)
        for case in campaign_cases(store, "campaign_01")
    }
    assert len(campaign_guardrails) == 1  # scored cases share one requirement
    assert result.inherited_guardrail == (
        selected.secondary_metric,
        selected.secondary_operator,
        selected.secondary_limit_pct,
    )
    context = render_context(result)
    metric, operator, limit = result.inherited_guardrail
    assert f"{metric} {operator} {limit}%" in context
    assert selected.as_of.isoformat() in context


# 6: equal dates are broken deterministically.
def test_equal_dates_use_a_deterministic_tie_breaker(store):
    cases = cases_with_location(store, "campaign_01", "New York City")
    newest = max(case.as_of for case in cases)
    tied = sorted(case.case_id for case in cases if case.as_of == newest)
    assert len(tied) > 1
    result = discover_context(f"IKEA in New York {newest.isoformat()}", store)
    assert result.case_id == tied[0]


# 7: no eligible case gives a useful clarification.
def test_no_eligible_case_clarifies(store):
    result = discover_context("IKEA net value", store)
    assert result.case_id is None
    assert result.clarification is not None
    assert "Available objectives" in result.clarification

    dated = discover_context("IKEA in New York 2026-12-31", store)
    assert dated.case_id is None
    assert "No case matches" in dated.clarification


# 8: ambiguous campaign names still ask.
def test_ambiguous_campaigns_still_ask(store):
    result = discover_context("Target and IKEA both want a plan", store)
    assert result.campaign_id is None
    assert "more than one campaign" in result.clarification


# 9: scored and sample sources never mix.
def test_source_separation(store):
    wrong = discover_context("IKEA case_02 in New York", store, source="scored")
    assert wrong.case_id is None
    assert "sample" in wrong.clarification
    assert "not the scored" in wrong.clarification

    wrong = discover_context("IKEA case_50 in New York", store, source="sample")
    assert wrong.case_id is None
    assert "scored" in wrong.clarification

    scored = discover_context("IKEA in New York", store, source="scored")
    sample = discover_context("IKEA in New York", store, source="sample")
    assert "case_02" not in scored.candidate_case_ids
    assert set(sample.candidate_case_ids) == {"case_02"}


# 10: genuine clarifications never call Gemini.
def test_no_gemini_call_on_genuine_clarification(store):
    client = RecordingClient()
    discovery, result, final = tester.interpret_with_discovery(
        "Target and IKEA want a plan", store, client=client
    )
    assert discovery.clarification is not None
    assert result is None and final is None
    assert client.models.calls == 0


# 12: the selected case's evidence is never mixed with another case.
def test_selected_case_evidence_is_not_mixed(store):
    result = discover_context("IKEA in New York", store)
    bundle = store.bundle(result.case_id)
    assert all(scope.case_id == result.case_id for scope in bundle.scopes)

    normalized = NormalizedRequest(
        campaign_id=result.campaign_id,
        reference_case_id=result.case_id,
        budget_usd=Decimal("150"),
        include_scope_ids=(),
        exclude_scope_ids=(),
        objective=None,
        success_event=None,
        secondary_constraint=None,
        creative_requested=False,
        comparison_requested=False,
    )
    adaptation = adapt_case(bundle, normalized)
    assert isinstance(adaptation, AdaptedCase)
    selected_scopes = {scope.scope_id for scope in store.scopes.for_case(result.case_id)}
    adapted_scopes = {scope.scope_id for scope in adaptation.bundle.scopes}
    assert adapted_scopes <= selected_scopes
    assert all(
        scope.case_id == result.case_id for scope in adaptation.bundle.scopes
    )


# Final source-quote validation still uses the user's own words.
def test_final_validation_uses_the_original_user_text(store):
    text = "IKEA case_50 in New York with $150"

    context_only = RecordingClient(
        json.dumps(payload_for(store, quotes=["Reference case: case_50"]))
    )
    _, _, final = tester.interpret_with_discovery(text, store, client=context_only)
    assert final is not None and not final.ok
    assert "quote_not_verbatim" in {issue.code for issue in final.issues}

    grounded = RecordingClient(
        json.dumps(payload_for(store, quotes=["New York"]))
    )
    _, _, final = tester.interpret_with_discovery(text, store, client=grounded)
    assert final is not None and final.ok, final.issues if final else None
