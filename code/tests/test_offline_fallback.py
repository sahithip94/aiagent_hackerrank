"""Mocked tests for Gemini-unavailable handling. No API calls."""

from __future__ import annotations

import argparse
import json
from decimal import Decimal

import pytest

from orchestrate.nl import service as tester
from orchestrate.nl.gemini import is_recoverable_error
from orchestrate.nl.offline import OFFLINE_NOTICE, offline_interpretation

TEXT = "IKEA has a $500 budget for New York City. Recommend a placement."


class FakeServerError(Exception):
    def __init__(self, code: int, message: str) -> None:
        self.code = code
        super().__init__(message)


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = None


class FakeModels:
    def __init__(self, outcome) -> None:
        self.outcome = outcome

    def generate_content(self, **kwargs):
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class FakeClient:
    def __init__(self, outcome) -> None:
        self.models = FakeModels(outcome)


def make_args(**overrides) -> argparse.Namespace:
    base = dict(
        source="scored", model=None, explain=False, verbose=False, show_usage=False
    )
    base.update(overrides)
    return argparse.Namespace(**base)


RECOVERABLE = [
    FakeServerError(503, "503 UNAVAILABLE: the model is experiencing high demand"),
    FakeServerError(429, "429 RESOURCE_EXHAUSTED: quota"),
    TimeoutError("request timed out"),
    ConnectionError("connection reset"),
]


@pytest.mark.parametrize("error", RECOVERABLE)
def test_recoverable_errors_are_classified(error):
    assert is_recoverable_error(error)


def test_non_recoverable_error_is_not_classified():
    assert not is_recoverable_error(ValueError("bad payload"))


@pytest.mark.parametrize("error", RECOVERABLE)
def test_recoverable_error_uses_the_offline_path(store, capsys, error):
    turn = tester.converse_turn(store, make_args(), TEXT, None, client=FakeClient(error))
    assert turn.state is not None
    captured = capsys.readouterr()
    assert OFFLINE_NOTICE in captured.out
    assert "UNAVAILABLE" not in captured.out
    assert "503" not in captured.out


def test_malformed_model_response_uses_the_offline_path(store, capsys):
    turn = tester.converse_turn(
        store, make_args(), TEXT, None, client=FakeClient(FakeResponse("not json"))
    )
    assert turn.state is not None
    assert OFFLINE_NOTICE in capsys.readouterr().out


def test_successful_gemini_response_is_still_used(store, capsys):
    request = store.requests.get("case_274")
    payload = {
        "campaign_id": request.campaign_id,
        "reference_case_id": request.case_id,
        "budget_usd": "300",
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
        "source_quotes": ["New York City"],
    }
    turn = tester.converse_turn(
        store,
        make_args(),
        TEXT,
        None,
        client=FakeClient(FakeResponse(json.dumps(payload))),
    )
    assert turn.state is not None
    assert turn.state.normalized.budget_usd == Decimal("300")
    assert OFFLINE_NOTICE not in capsys.readouterr().out


def test_offline_interpretation_inherits_case_constraints(store):
    from orchestrate.nl.discovery import discover_context

    discovery = discover_context(TEXT, store)
    payload = offline_interpretation(store, discovery, TEXT)
    case = store.requests.get(discovery.case_id)
    assert payload["reference_case_id"] == discovery.case_id
    assert payload["objective"] == case.objective
    assert payload["success_event"] == case.success_event
    assert payload["secondary_constraint"]["metric"] == case.secondary_metric
    assert payload["budget_usd"] == "500"
    assert payload["include_locations"] == ["New York City"]


def test_offline_conflict_asks_instead_of_fabricating(store, capsys):
    text = "IKEA wants a net value plan for New York City."
    turn = tester.converse_turn(
        store,
        make_args(),
        text,
        None,
        client=FakeClient(FakeServerError(503, "503 UNAVAILABLE")),
    )
    assert turn.state is None
    output = capsys.readouterr().out
    assert "Clarification:" in output


def test_verbose_keeps_the_raw_error_on_stderr(store, capsys):
    tester.converse_turn(
        store,
        make_args(verbose=True),
        TEXT,
        None,
        client=FakeClient(FakeServerError(503, "503 UNAVAILABLE: high demand")),
    )
    captured = capsys.readouterr()
    assert OFFLINE_NOTICE in captured.out
    assert "503" in captured.err
