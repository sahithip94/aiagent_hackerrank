"""Tests for per-case orchestration, traces and failure handling."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Make code/main.py and the code/orchestrate package importable.
CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

import main as entrypoint  # noqa: E402
import orchestrate  # noqa: E402
from orchestrate.agent import (  # noqa: E402
    TRACE_SCHEMA,
    CampaignRunError,
    run_campaign,
    run_case,
)
from orchestrate.plan import build_final_row  # noqa: E402


def test_package_imports() -> None:
    assert orchestrate.__name__ == "orchestrate"


def test_main_is_callable() -> None:
    assert callable(entrypoint.main)


def walk(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)
    else:
        yield value


def test_run_case_builds_row_and_trace(store):
    result = run_case(store, "case_01", source="sample")
    bundle = store.bundle("case_01", source="sample")
    assert result.row == build_final_row(bundle)

    trace = result.trace.as_dict()
    assert trace["schema"] == TRACE_SCHEMA
    assert trace["case_id"] == "case_01"
    assert trace["source"] == "sample"
    assert trace["inputs"]["client_delivery_ids"]
    assert len(trace["metrics"]) == len(result.row.decision_metrics)
    assert len(trace["allocation"]["allocations"]) == len(result.row.allocations)
    assert trace["allocation"]["unallocated_budget_usd"] == str(
        result.row.unallocated_usd
    )
    assert trace["evidence_refs"] == [
        {"source_id": ref.source_id, "detail": ref.detail}
        for ref in result.row.evidence_refs
    ]
    assert tuple(trace["output"]) == (
        "case_id",
        "allocations_json",
        "unallocated_budget_usd",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
        "rationale",
    )


def test_trace_is_deterministic_and_float_free(store):
    first = run_case(store, "case_01", source="sample").trace
    second = run_case(store, "case_01", source="sample").trace
    assert first.payload_json == second.payload_json
    assert not any(
        isinstance(value, float) for value in walk(first.as_dict())
    )


def test_run_campaign_sample(store):
    run = run_campaign(store, source="sample")
    assert run.source == "sample"
    assert len(run.results) == 37
    assert [result.row.case_id for result in run.results] == list(
        store.sample_case_ids()
    )
    assert len({trace.case_id for trace in run.traces}) == 37


def test_run_campaign_scored(store):
    run = run_campaign(store, source="scored")
    assert len(run.results) == 500
    assert [result.row.case_id for result in run.results] == list(
        store.case_ids()
    )


def test_failure_is_reported_not_skipped(store):
    with pytest.raises(CampaignRunError) as raised:
        run_case(store, "case_does_not_exist")
    assert raised.value.case_id == "case_does_not_exist"
    assert raised.value.cause is not None


def test_run_campaign_stops_at_the_first_failure(store):
    with pytest.raises(CampaignRunError):
        run_campaign(
            store,
            source="sample",
            case_ids=("case_01", "case_does_not_exist"),
        )
