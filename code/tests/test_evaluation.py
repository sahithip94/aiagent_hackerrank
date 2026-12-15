"""Tests for the independent evaluator, including corrupted output rows.

Each corruption is real input to the evaluator: a valid generated row is
mutated in exactly one way, and the evaluator must reject it for the expected
check. The good rows come from the actual pipeline so the evaluator is tested
against the real contract, not a hand-made approximation.
"""

from __future__ import annotations

import json
from decimal import Decimal

from evaluation.evaluate import (
    FAIL,
    PASS,
    evaluate,
    evaluate_row,
)
from orchestrate.plan import build_final_row, final_row_to_output


def good_row(store, case_id: str) -> dict[str, str]:
    return final_row_to_output(build_final_row(store.bundle(case_id)))


def failing_steps(verdict) -> set[str]:
    return {check.step for check in verdict.checks if check.status == FAIL}


def mutated(row: dict[str, str], column: str, change) -> dict[str, str]:
    items = json.loads(row[column])
    change(items)
    new_row = dict(row)
    new_row[column] = json.dumps(items)
    return new_row


def test_good_rows_pass(store):
    for case_id in ("case_36", "case_54", "case_58", "case_164", "case_189", "case_293"):
        verdict = evaluate_row(store, good_row(store, case_id))
        assert verdict.status == PASS, (case_id, verdict.failures)


def test_header_corruption_is_rejected(store):
    row = good_row(store, "case_36")
    broken = {key: value for key, value in row.items() if key != "rationale"}
    verdict = evaluate_row(store, broken)
    assert verdict.status == FAIL
    assert "output_header" in failing_steps(verdict)


def test_invalid_json_is_rejected(store):
    row = good_row(store, "case_36")
    row["allocations_json"] = "{not json"
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "allocations_json" in failing_steps(verdict)


def test_budget_mismatch_is_rejected(store):
    row = good_row(store, "case_36")
    row = dict(row)
    row["unallocated_budget_usd"] = str(
        Decimal(row["unallocated_budget_usd"]) + Decimal("1")
    )
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "budget_conservation" in failing_steps(verdict)


def test_invented_evidence_is_rejected(store):
    row = mutated(
        good_row(store, "case_36"),
        "evidence_refs_json",
        lambda items: items.append({"source_id": "invented_1", "detail": "x"}),
    )
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "evidence_ownership" in failing_steps(verdict)


def test_post_cutoff_evidence_is_rejected(store):
    # outcome-report_1882 is dated one day after case_164's as_of.
    row = mutated(
        good_row(store, "case_164"),
        "evidence_refs_json",
        lambda items: items.append(
            {"source_id": "outcome-report_1882", "detail": "late report"}
        ),
    )
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "evidence_ownership" in failing_steps(verdict)


def test_pending_claimed_confirmed_is_rejected(store):
    row = good_row(store, "case_58")

    def promote(items):
        target = next(
            item for item in items if item["primary"]["status"] == "pending"
        )
        target["primary"]["status"] = "confirmed"
        target["primary"]["value"] = 1

    verdict = evaluate_row(store, mutated(row, "decision_metrics_json", promote))
    assert verdict.status == FAIL
    assert {"primary_recompute", "status_honesty"} & failing_steps(verdict)


def test_flipped_guardrail_is_rejected(store):
    row = good_row(store, "case_189")

    def flip(items):
        target = next(
            item for item in items if item["secondary"]["meets_limit"] is True
        )
        target["secondary"]["meets_limit"] = False

    verdict = evaluate_row(store, mutated(row, "decision_metrics_json", flip))
    assert verdict.status == FAIL
    assert "secondary_recompute" in failing_steps(verdict)


def test_ad_cap_violation_is_rejected(store):
    row = good_row(store, "case_54")
    row = dict(row)
    allocations = json.loads(row["allocations_json"])
    allocations[0]["allocation_usd"] = 151  # ad cap is 150
    row["allocations_json"] = json.dumps(allocations)
    row["unallocated_budget_usd"] = "9"  # keep the budget sum intact
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "ad_cap" in failing_steps(verdict)


def test_scope_cap_violation_is_rejected(store):
    row = good_row(store, "case_36")
    row = dict(row)
    allocations = json.loads(row["allocations_json"])
    allocations[0]["allocation_usd"] = 126  # scope cap is 125, budget 125
    row["allocations_json"] = json.dumps(allocations)
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert {"budget_conservation", "scope_cap"} <= failing_steps(verdict)


def test_metric_for_ineligible_scope_is_rejected(store):
    case_id = next(
        candidate
        for candidate in store.case_ids()
        if any(not scope.eligible for scope in store.scopes.for_case(candidate))
    )
    row = good_row(store, case_id)
    ineligible = next(
        scope for scope in store.scopes.for_case(case_id) if not scope.eligible
    )
    metric = json.loads(row["decision_metrics_json"])[0]
    metric["scope"] = {"scope_id": ineligible.scope_id}
    row = dict(row)
    row["decision_metrics_json"] = json.dumps(
        [*json.loads(row["decision_metrics_json"]), metric]
    )
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "pair_ownership" in failing_steps(verdict)


def test_creative_with_unknown_ad_is_rejected(store):
    row = mutated(
        good_row(store, "case_36"),
        "creative_recommendations_json",
        lambda items: items.append(
            {
                "ad_variant_id": "ad_not_real",
                "element": "copy",
                "proposed_change": "change it",
            }
        ),
    )
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "creative_grounding" in failing_steps(verdict)


def test_analyzed_comparison_must_exist(store):
    row = mutated(
        good_row(store, "case_36"),
        "comparisons_json",
        lambda items: items.append(
            {
                "status": "analyzed",
                "comparison_id": "ab-test_9999",
                "arms": ["arm_01", "arm_02"],
                "varied": ["x"],
                "held_fixed": ["y"],
                "finding": "invented",
            }
        ),
    )
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "comparison_grounding" in failing_steps(verdict)


def test_rationale_must_name_funded_ads(store):
    row = good_row(store, "case_36")
    row = dict(row)
    row["rationale"] = "Nothing to say."
    verdict = evaluate_row(store, row)
    assert verdict.status == FAIL
    assert "rationale" in failing_steps(verdict)


def test_file_coverage_requires_every_case(store):
    rows = [good_row(store, "case_36")]
    run = evaluate(store, rows)
    assert any(check.status == FAIL for check in run.coverage)
    assert run.failed == 499  # every scored case except case_36 is missing
    # The one supplied case still gets a verdict.
    supplied = next(verdict for verdict in run.verdicts if verdict.case_id == "case_36")
    assert supplied.status == PASS


def test_duplicate_rows_are_rejected(store):
    row = good_row(store, "case_36")
    run = evaluate(store, [row, row])
    assert any(
        check.status == FAIL and "duplicate" in check.detail for check in run.coverage
    )
