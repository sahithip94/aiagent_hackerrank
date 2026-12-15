"""Tests for the evidence-grounded explanation layer.

All Gemini calls are mocked; no API request is made.
"""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal

from orchestrate.nl.explainer import (
    build_fact_sheet,
    deterministic_explanation,
    explain_with_gemini,
    validate_explanation,
)
from orchestrate.nl import service as tester
from orchestrate.allocation import build_allocation
from orchestrate.metrics import build_case_metrics
from orchestrate.plan import build_final_row, final_row_to_output
from orchestrate.plan.citations import build_citation_index
from orchestrate.nl.presenter import present_summary


class FakeUsage:
    prompt_token_count = 40
    candidates_token_count = 20
    total_token_count = 60
    thoughts_token_count = 0


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = FakeUsage()


class FakeModels:
    def __init__(self, outcome) -> None:
        self.outcome = outcome
        self.calls = 0

    def generate_content(self, *, model, contents, config):
        self.calls += 1
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class FakeClient:
    def __init__(self, outcome) -> None:
        self.models = FakeModels(outcome)


def case_274(store, budget: str = "500"):
    bundle = store.bundle("case_274")
    bundle = replace(bundle, request=replace(bundle.request, budget_usd=Decimal(budget)))
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    row = build_final_row(bundle, metrics, plan)
    row = tester.creative_presentation(
        bundle, metrics, plan, row, user_text="Recommend a creative strategy."
    )
    facts = build_fact_sheet(bundle, metrics, plan, row)
    return bundle, metrics, plan, row, facts


def valid_response(facts) -> dict:
    return {
        "recommendation": {
            "text": "Fund ad_01 in New York City with $120.",
            "fact_keys": [
                "allocations[0].ad_id",
                "allocations[0].market",
                "allocations[0].amount_usd",
            ],
        },
        "selected_reasons": [
            {
                "text": "ad_01 passes at 9.09% against the 12% limit.",
                "fact_keys": [
                    "allocations[0].guardrail_value_pct",
                    "allocations[0].guardrail_limit_pct",
                ],
            }
        ],
        "alternatives": [
            {
                "text": "ad_05 was not funded because the placement cap was already used.",
                "fact_keys": [
                    "alternatives[0].ad_id",
                    "alternatives[0].skip_reason",
                ],
            }
        ],
        "budget": {
            "text": "$380 remains unallocated.",
            "fact_keys": ["unallocated_budget_usd"],
        },
        "creative": {
            "text": "Rewrite the second sentence of the copy.",
            "fact_keys": ["creative[0].element"],
        },
        "limitations": {
            "text": "Evidence cutoff 2026-01-31.",
            "fact_keys": ["case.reporting_cutoff"],
        },
        "next_action": {
            "text": "Reopen the market cap to use the rest.",
            "fact_keys": ["unallocated_budget_usd"],
        },
    }


# 1
def test_fact_sheet_allocations_and_unallocated(store):
    bundle, metrics, plan, row, facts = case_274(store)
    assert facts["allocations"][0]["ad_id"] == "ad_01"
    assert facts["allocations"][0]["market"] == "New York City"
    assert facts["allocations"][0]["amount_usd"] == "120"
    assert facts["unallocated_budget_usd"] == "380"


# 2
def test_fact_sheet_includes_every_skip_reason(store):
    bundle, metrics, plan, row, facts = case_274(store)
    expected = {(skip.pair.ad_id, skip.reason) for skip in plan.skips}
    actual = {
        (item["ad_id"], item["skip_reason"]) for item in facts["alternatives"]
    }
    assert actual == expected
    assert facts["alternatives"][0]["skip_category"] == "placement_cap"


# 3
def test_fact_sheet_guardrail_values(store):
    bundle, metrics, plan, row, facts = case_274(store)
    first = facts["allocations"][0]
    assert first["guardrail_metric"] == bundle.request.secondary_metric
    assert first["guardrail_limit_pct"] == bundle.request.secondary_limit_pct
    assert first["guardrail_passes"] is True
    assert first["guardrail_value_pct"] == "9.09"


# 4
def test_evidence_belongs_to_the_adapted_case(store):
    bundle, metrics, plan, row, facts = case_274(store)
    index = build_citation_index(bundle)
    assert facts["evidence_ids"]
    assert all(index.has(source_id) for source_id in facts["evidence_ids"])


# 5
def test_no_foreign_case_evidence(store):
    bundle, metrics, plan, row, facts = case_274(store)
    foreign = store.bundle("case_50")
    foreign_ids = (
        {scope.scope_id for scope in foreign.scopes}
        | {delivery.delivery_id for delivery in foreign.client_deliveries}
        | {
            report.report_id
            for report in (*foreign.outcome_reports, *foreign.secondary_reports)
        }
    )
    assert not set(facts["evidence_ids"]) & foreign_ids


# 6
def test_deterministic_explanation_distinguishes_cap_from_guardrail(store):
    _, _, _, _, cap_facts = case_274(store)
    cap_text = deterministic_explanation(cap_facts)
    assert "placement cap was already used" in cap_text
    assert "underperform" not in cap_text.lower()

    bundle = store.bundle("case_02", source="sample")
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    row = build_final_row(bundle, metrics, plan)
    guardrail_text = deterministic_explanation(
        build_fact_sheet(bundle, metrics, plan, row)
    )
    assert "failed the performance guardrail" in guardrail_text
    cap_lines = [
        line for line in guardrail_text.splitlines() if "placement cap" in line
    ]
    assert cap_lines
    assert "underperform" not in " ".join(cap_lines).lower()


# 7
def test_valid_mocked_explanation_is_accepted(store):
    _, _, _, _, facts = case_274(store)
    client = FakeClient(FakeResponse(json.dumps(valid_response(facts))))
    result = explain_with_gemini(facts, client=client)
    assert result.error is None
    assert result.problems == ()
    assert result.source == "gemini"
    assert result.text.startswith("Fund ad_01")
    assert "Recommendation:" not in result.text
    assert result.usage.total_tokens == 60


# 8
def test_invented_evidence_references_are_rejected(store):
    _, _, _, _, facts = case_274(store)
    response = valid_response(facts)
    response["budget"] = {
        "text": "See ad_99 and outcome-report_9999.",
        "fact_keys": ["unallocated_budget_usd"],
    }
    problems = validate_explanation(response, facts)
    assert any("unknown ad" in problem for problem in problems)
    assert any("internal identifier" in problem for problem in problems)


# 9
def test_invented_numbers_and_dates_are_rejected(store):
    _, _, _, _, facts = case_274(store)
    response = valid_response(facts)
    response["budget"] = {
        "text": "$999 remains on 2027-01-01.",
        "fact_keys": ["unallocated_budget_usd"],
    }
    problems = validate_explanation(response, facts)
    assert any("unknown money" in problem for problem in problems)
    assert any("unknown date" in problem for problem in problems)


# 10
def test_contradictory_allocation_is_rejected(store):
    _, _, _, _, facts = case_274(store)
    response = valid_response(facts)
    response["recommendation"] = {
        "text": "Fund ad_01 with $130.",
        "fact_keys": ["allocations[0].ad_id", "allocations[0].amount_usd"],
    }
    problems = validate_explanation(response, facts)
    assert any("130" in problem for problem in problems)


# 11
def test_unsupported_claims_are_rejected(store):
    _, _, _, _, facts = case_274(store)
    response = valid_response(facts)
    response["alternatives"] = [
        {
            "text": "ad_05 underperformed and should be dropped.",
            "fact_keys": ["alternatives[0].ad_id", "alternatives[0].skip_reason"],
        }
    ]
    problems = validate_explanation(response, facts)
    assert any("underperformance" in problem for problem in problems)

    response = valid_response(facts)
    response["budget"] = {
        "text": "Budget is fine.",
        "fact_keys": ["not.a.real.key"],
    }
    assert any("unknown fact keys" in problem for problem in validate_explanation(response, facts))


# 12
def test_api_error_falls_back_to_deterministic(store):
    _, _, _, _, facts = case_274(store)
    result = explain_with_gemini(facts, client=FakeClient(RuntimeError("boom")))
    assert result.source == "deterministic"
    assert result.text == present_summary(facts)
    assert "Recommendation:" not in result.text
    assert "RuntimeError" in result.error


def test_rounded_percentage_is_rejected(store):
    _, _, _, _, facts = case_274(store)
    response = valid_response(facts)
    response["selected_reasons"] = [
        {
            "text": "ad_01 passes at 9.1% against the 12% limit.",
            "fact_keys": [
                "allocations[0].guardrail_value_pct",
                "allocations[0].guardrail_limit_pct",
            ],
        }
    ]
    problems = validate_explanation(response, facts)
    assert any("9.1" in problem for problem in problems)


def test_unsupported_causal_claim_is_rejected(store):
    _, _, _, _, facts = case_274(store)
    response = valid_response(facts)
    response["budget"] = {
        "text": "ad_05 was capped because ad_01 took the budget.",
        "fact_keys": ["unallocated_budget_usd"],
    }
    problems = validate_explanation(response, facts)
    assert any("causal claim" in problem for problem in problems)


def test_empty_alternatives_allowed_only_when_there_are_none(store):
    _, _, _, _, facts = case_274(store)
    response = valid_response(facts)
    response["alternatives"] = []
    assert validate_explanation(response, facts)  # an alternative exists
    assert validate_explanation(response, dict(facts, alternatives=[])) == ()


def test_dynamic_schema_enumerates_the_real_fact_keys(store):
    from orchestrate.nl.explainer import _fact_index, explanation_schema

    _, _, _, _, facts = case_274(store)
    index = _fact_index(facts)
    schema = explanation_schema(index)
    enum = schema["properties"]["recommendation"]["properties"]["fact_keys"][
        "items"
    ]["enum"]
    assert enum == sorted(index)
    assert "allocations[0].amount_usd" in enum


# 13
def test_explanation_does_not_change_the_decision_row(store, monkeypatch, capsys):
    bundle = store.bundle("case_274")
    metrics = build_case_metrics(bundle)
    plan = build_allocation(bundle, metrics)
    row = build_final_row(bundle, metrics, plan)
    before = final_row_to_output(row)

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    returned, _ = tester.run_pipeline(
        store, bundle, verbose=False, explain=True
    )
    capsys.readouterr()
    assert final_row_to_output(returned) == before


# 14
def test_explain_disabled_makes_no_second_call(store, monkeypatch, capsys):
    def must_not_be_called(*args, **kwargs):
        raise AssertionError("explain_with_gemini was called")

    monkeypatch.setattr(tester, "explain_with_gemini", must_not_be_called)
    tester.run_pipeline(store, store.bundle("case_274"), verbose=False, explain=False)
    capsys.readouterr()


# 15
def test_user_facing_output_has_no_internal_ids(store):
    _, _, _, _, facts = case_274(store)
    texts = [
        deterministic_explanation(facts),
        "\n".join(
            claim["text"]
            for claim in valid_response(facts).values()
            if isinstance(claim, dict)
        ),
    ]
    banned = (
        "case_",
        "scope_",
        "delivery_",
        "outcome-report_",
        "secondary-report_",
        "video-segment_",
        "ad-limit_",
        "ab-test_",
    )
    for text in texts:
        for prefix in banned:
            assert prefix not in text
