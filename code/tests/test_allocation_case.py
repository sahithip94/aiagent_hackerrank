"""Integration tests for allocation against the real dataset.

Needs ``ORCHESTRATE_DATASET``; see ``conftest.py``. The golden part compares
the 37 worked sample allocations as mappings (array order is not part of the
contract), and the invariant part runs all 500 scored requests.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from decimal import Decimal

from orchestrate.allocation import build_allocation
from orchestrate.allocation.policy import ineligibility_reason
from orchestrate.metrics.models import PROJECTED


def test_golden_sample_allocations(store, sample_metrics):
    rows = list(
        csv.DictReader(
            (store.dataset_root / "sample_output.csv").open(encoding="utf-8")
        )
    )
    by_case = {metrics.case_id: metrics for metrics in sample_metrics}
    total = 0
    problems = []
    for row in rows:
        case_id = row["case_id"]
        plan = build_allocation(store.bundle(case_id, source="sample"), by_case[case_id])
        expected = {
            (entry["ad_variant_id"], entry["scope"]["scope_id"]): Decimal(
                str(entry["allocation_usd"])
            )
            for entry in json.loads(row["allocations_json"])
        }
        actual = {
            (allocation.pair.ad_id, allocation.pair.scope_id): allocation.amount_usd
            for allocation in plan.allocations
        }
        total += len(expected)
        if actual != expected:
            problems.append((case_id, sorted(actual.items()), sorted(expected.items())))
        if plan.unallocated_usd != Decimal(str(row["unallocated_budget_usd"])):
            problems.append(
                (case_id, "unallocated", plan.unallocated_usd, row["unallocated_budget_usd"])
            )
    assert len(rows) == 37
    assert total == 59
    assert not problems, problems


def test_full_dataset_invariants(store, scored_metrics):
    budgets = {request.case_id: request.budget_usd for request in store.requests.all()}
    policies = Counter()

    for case_metrics in scored_metrics:
        plan = build_allocation(store.bundle(case_metrics.case_id), case_metrics)
        policies[plan.policy] += 1
        budget = budgets[case_metrics.case_id]

        total = sum(
            (allocation.amount_usd for allocation in plan.allocations), Decimal("0")
        )
        assert total + plan.unallocated_usd == budget
        assert plan.unallocated_usd >= 0

        pairs = {pair.pair: pair for pair in case_metrics.pairs}
        funded = {allocation.pair for allocation in plan.allocations}
        assert len(funded) == len(plan.allocations)

        scope_totals: dict[str, Decimal] = {}
        for allocation in plan.allocations:
            assert isinstance(allocation.amount_usd, Decimal)
            assert allocation.amount_usd > 0
            assert allocation.pair in pairs
            if allocation.ad_cap_usd is not None:
                assert allocation.amount_usd <= allocation.ad_cap_usd
            scope_totals[allocation.pair.scope_id] = (
                scope_totals.get(allocation.pair.scope_id, Decimal("0"))
                + allocation.amount_usd
            )
            pair = pairs[allocation.pair]
            if pair.primary.status == PROJECTED or allocation.binding == "option_plan":
                assert plan.policy in ("block-v1", "option-plan-v1")
                assert allocation.binding in ("block", "option_plan")
            else:
                assert ineligibility_reason(pair) is None

        for scope_id, amount in scope_totals.items():
            scope_cap = store.scopes.get(scope_id).max_spend_usd
            if scope_cap is not None:
                assert amount <= scope_cap

        skipped = {skip.pair for skip in plan.skips}
        assert skipped == set(pairs) - funded
        assert all(skip.reason for skip in plan.skips)

        if plan.policy == "block-v1":
            assert len(plan.allocations) <= 1
            for allocation in plan.allocations:
                assert allocation.amount_usd == pairs[allocation.pair].ad_limit.reservation_usd

    assert policies == Counter(
        {"greedy-v1": 478, "block-v1": 20, "option-plan-v1": 2}
    )


def test_option_plan_regressions(store, scored_metrics):
    by_case = {metrics.case_id: metrics for metrics in scored_metrics}

    # The template says "Buy each option at most once" and the bundle overlaps
    # the standalone buys, so O1+O2 is legal while the bundle excludes both.
    # case_293: the 10% rollout rate is exactly 4/40, so the pair of
    # standalones beats the bundle on orders.
    seattle = build_allocation(store.bundle("case_293"), by_case["case_293"])
    assert {
        (allocation.pair.ad_id, allocation.pair.scope_id): allocation.amount_usd
        for allocation in seattle.allocations
    } == {("ad_13", "scope_291"): Decimal("60"), ("ad_12", "scope_292"): Decimal("60")}
    assert seattle.unallocated_usd == Decimal("0")

    # case_442 adds a 12% per-market cap: Seattle video is 3/20 = 15% alone,
    # so the pair of standalones is infeasible and the bundle wins.
    boston = build_allocation(store.bundle("case_442"), by_case["case_442"])
    assert {
        (allocation.pair.ad_id, allocation.pair.scope_id): allocation.amount_usd
        for allocation in boston.allocations
    } == {("ad_13", "scope_293"): Decimal("42"), ("ad_12", "scope_294"): Decimal("58")}
    assert boston.unallocated_usd == Decimal("20")


def test_allocation_is_deterministic(store):
    case_metrics = build_allocation(store.bundle("case_01", source="sample"))
    again = build_allocation(store.bundle("case_01", source="sample"))
    assert case_metrics == again
