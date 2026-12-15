"""Mocked tests for the Gemini integration. No API request is ever made."""

from __future__ import annotations

import json

import pytest

from orchestrate.nl.gemini import (
    DEFAULT_MODEL,
    GeminiConfigError,
    api_key_from_env,
    build_prompt,
    interpret_request,
    load_schema,
    model_from_env,
)

USER_TEXT = "Spend $150 in New York City and exclude Chicago."


def base_payload() -> dict:
    return {
        "campaign_id": "campaign_01",
        "reference_case_id": "case_02",
        "budget_usd": "150",
        "include_locations": ["New York City"],
        "exclude_locations": ["Chicago"],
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
        "source_quotes": ["New York City", "Chicago"],
    }


class FakeUsage:
    prompt_token_count = 11
    candidates_token_count = 7
    total_token_count = 18
    thoughts_token_count = 0


class FakeResponse:
    def __init__(self, text: str, *, usage: bool = True) -> None:
        self.text = text
        self.usage_metadata = FakeUsage() if usage else None


class FakeModels:
    def __init__(self, outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class FakeClient:
    def __init__(self, *outcomes) -> None:
        self.models = FakeModels(outcomes)


def test_valid_gemini_json_response(store):
    client = FakeClient(FakeResponse(json.dumps(base_payload())))
    result = interpret_request(USER_TEXT, store=store, client=client)
    assert result.error is None
    assert result.validation is not None and result.validation.ok
    assert result.payload == base_payload()
    assert result.usage.prompt_tokens == 11
    assert result.usage.output_tokens == 7
    assert result.usage.total_tokens == 18
    assert result.attempts == 1

    call = client.models.calls[0]
    assert call["model"] == DEFAULT_MODEL
    assert call["config"]["response_mime_type"] == "application/json"
    assert call["config"]["response_json_schema"] == load_schema()
    assert USER_TEXT in call["contents"]


def test_malformed_json(store):
    client = FakeClient(FakeResponse("{not json"))
    result = interpret_request(USER_TEXT, store=store, client=client)
    assert result.payload is None
    assert result.error.startswith("Gemini returned malformed JSON")
    assert result.usage.total_tokens == 18


def test_missing_api_key(store, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(GeminiConfigError):
        interpret_request(USER_TEXT, store=store)


def test_api_error_is_reported_safely(store):
    client = FakeClient(RuntimeError("quota exceeded"))
    result = interpret_request(USER_TEXT, store=store, client=client)
    assert result.payload is None
    assert result.error == "RuntimeError: quota exceeded"
    assert result.attempts == 1


def test_clarification_required_response(store):
    payload = base_payload()
    payload["clarification_required"] = True
    payload["clarification_question"] = "Which market should I use?"
    client = FakeClient(FakeResponse(json.dumps(payload)))
    result = interpret_request(USER_TEXT, store=store, client=client)
    assert result.validation is not None and not result.validation.ok
    assert result.clarification == "Which market should I use?"
    assert "interpretation rejected" in result.error


def test_validator_rejection_after_valid_json(store):
    payload = base_payload()
    payload["campaign_id"] = "campaign_99"
    client = FakeClient(FakeResponse(json.dumps(payload)))
    result = interpret_request(USER_TEXT, store=store, client=client)
    assert result.payload == payload
    assert result.validation is not None and not result.validation.ok
    assert "unknown_campaign" in {issue.code for issue in result.validation.issues}
    assert result.error.startswith("interpretation rejected")


def test_no_retry_by_default(store):
    client = FakeClient(TimeoutError("slow"), FakeResponse(json.dumps(base_payload())))
    result = interpret_request(USER_TEXT, store=store, client=client)
    assert result.attempts == 1
    assert "TimeoutError" in result.error
    assert len(client.models.calls) == 1


def test_retry_is_opt_in_and_bounded(store):
    client = FakeClient(TimeoutError("slow"), FakeResponse(json.dumps(base_payload())))
    result = interpret_request(
        USER_TEXT, store=store, client=client, max_attempts=2
    )
    assert result.attempts == 2
    assert result.error is None
    assert len(client.models.calls) == 2


def test_model_configuration(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    assert model_from_env() == DEFAULT_MODEL
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-model")
    assert model_from_env() == "gemini-test-model"


def test_api_key_is_read_but_never_in_the_result(store, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-key-value")
    assert api_key_from_env() == "secret-key-value"
    client = FakeClient(FakeResponse(json.dumps(base_payload())))
    result = interpret_request(USER_TEXT, store=store, client=client)
    assert "secret-key-value" not in repr(result)
    assert "secret-key-value" not in json.dumps(result.raw_text)


def test_prompt_never_contains_campaign_records(store):
    prompt = build_prompt(USER_TEXT)
    assert "delivery_" not in prompt
    assert "outcome-report" not in prompt
    assert USER_TEXT in prompt


def test_empty_user_text(store):
    with pytest.raises(GeminiConfigError):
        interpret_request("   ", store=store, client=FakeClient())
