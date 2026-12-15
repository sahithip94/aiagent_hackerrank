"""Serialization tests and the full 500-request validation run."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from decimal import Decimal

from orchestrate.plan import (
    HEADER,
    build_final_row,
    build_final_rows,
    final_row_to_output,
    to_json,
    validate_row,
)
from orchestrate.plan.models import EvidenceRef

JSON_COLUMNS = (
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
)


def test_to_json_keeps_decimals_exact():
    assert to_json(Decimal("55.00")) == "55"
    assert to_json(Decimal("3.94")) == "3.94"
    assert to_json(Decimal("0.000001")) == "0.000001"
    assert to_json({"a": [Decimal("1.50"), None]}) == '{"a":[1.5,null]}'
    assert to_json(()) == "[]"
    assert to_json("caf\u00e9") == '"caf\u00e9"'


def test_output_row_has_the_contract_columns(store):
    row = build_final_row(store.bundle("case_01", source="sample"))
    output = final_row_to_output(row)
    assert tuple(output) == HEADER
    for key in JSON_COLUMNS:
        assert isinstance(json.loads(output[key]), list)
        assert "\n" not in output[key]
        output[key].encode("utf-8")
    output["rationale"].encode("utf-8")


def test_validation_rejects_uncitable_evidence_and_bad_budget(store):
    bundle = store.bundle("case_01", source="sample")
    row = build_final_row(bundle)
    bad_citation = replace(
        row,
        evidence_refs=row.evidence_refs + (EvidenceRef("invented_1", "not real"),),
    )
    assert any("uncitable" in problem for problem in validate_row(bad_citation, bundle))

    bad_budget = replace(row, unallocated_usd=row.unallocated_usd + Decimal("1"))
    assert any("budget" in problem for problem in validate_row(bad_budget, bundle))


def test_row_is_deterministic(store):
    bundle = store.bundle("case_36")
    assert build_final_row(bundle) == build_final_row(bundle)


def test_full_500_request_run(store):
    rows = build_final_rows(store)
    assert len(rows) == 500

    # Stage 4A statuses and Stage 4B allocations are carried, not recomputed.
    assert Counter(
        pair.primary.status for row in rows for pair in row.decision_metrics
    ) == Counter(
        {"confirmed": 1026, "projected": 40, "pending": 31, "unavailable": 10}
    )
    assert Counter(
        pair.secondary.status for row in rows for pair in row.decision_metrics
    ) == Counter({"confirmed": 1095, "pending": 12})
    assert sum(len(row.allocations) for row in rows) == 587

    for row in rows:
        output = final_row_to_output(row)
        assert tuple(output) == HEADER
        for key in JSON_COLUMNS:
            parsed = json.loads(output[key])
            assert isinstance(parsed, list)
        assert validate_row(row, store.bundle(row.case_id)) == ()
