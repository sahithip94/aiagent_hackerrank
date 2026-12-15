"""Deterministic rationale text built only from decided facts.

Every sentence is backed by a Stage 4A value or a Stage 4B record: the funded
pairs, the guardrail trade-off, a pending settle date against the deadline, and
why money was left unallocated.
"""

from __future__ import annotations

from decimal import Decimal

from orchestrate.data.bundle import CaseBundle
from orchestrate.metrics.models import CaseMetrics, PairMetrics, quantize_2dp

from orchestrate.allocation.models import AllocationPlan


def _money(value: Decimal) -> str:
    return "$" + format(value.normalize(), "f")


def _where(bundle: CaseBundle, pair: PairMetrics) -> str:
    for scope in bundle.scopes:
        if scope.scope_id == pair.pair.scope_id:
            return scope.region or scope.country
    return pair.pair.scope_id


def _settles_on(pair: PairMetrics) -> str | None:
    for evidence in (*pair.outcome_evidence, *pair.secondary_evidence):
        if evidence.selected is not None and evidence.selected.ref.settles_on:
            return evidence.selected.ref.settles_on.isoformat()
    return None


def _unallocated_reason(plan: AllocationPlan) -> str:
    reasons = {skip.reason for skip in plan.skips}
    if "block_not_positive" in reasons or "block_not_selected" in reasons:
        return "because only one signed block can be booked"
    if any(reason.startswith("option_plan") for reason in reasons):
        return "because no further option fits the caps and the limit"
    if "scope_cap_exhausted" in reasons or "zero_scope_cap" in reasons:
        return "because the remaining placements have no spend room"
    if "budget_exhausted" in reasons:
        return "because the budget is committed"
    return "because no remaining pair has both a passing guardrail and spend room"


def build_rationale(
    bundle: CaseBundle,
    metrics: CaseMetrics,
    plan: AllocationPlan,
    comparisons: tuple = (),
) -> str:
    """One short paragraph explaining the plan and its constraints."""
    request = bundle.request
    funded = {allocation.pair for allocation in plan.allocations}
    pairs_by_key = {pair.pair: pair for pair in metrics.pairs}
    parts: list[str] = []

    if plan.allocations:
        entries = ", ".join(
            f"{allocation.pair.ad_id} in {_where(bundle, pairs_by_key[allocation.pair])} "
            f"({_money(allocation.amount_usd)})"
            for allocation in plan.allocations
        )
        parts.append(f"Fund {entries}.")
    elif request.budget_usd == 0:
        parts.append("Hold: the request has no budget today.")
    else:
        parts.append("Hold: nothing clears the guardrail and spend caps today.")

    rejected = [
        pair
        for pair in metrics.pairs
        if pair.secondary.meets_limit is False
        and pair.primary.value is not None
        and pair.pair not in funded
    ]
    if rejected:
        better = min(
            rejected,
            key=lambda pair: (pair.primary.value, pair.pair.scope_id, pair.pair.ad_id),
        )
        if request.objective == "cost_per_outcome":
            lead = f"is cheaper at {_money(better.primary.value)} per outcome"
        elif request.objective == "net_value":
            lead = f"has higher net value at {_money(better.primary.value)}"
        else:
            lead = f"confirms more outcomes ({int(better.primary.value)})"
        parts.append(
            f"{better.pair.ad_id} in {_where(bundle, better)} {lead}, but its "
            f"{better.secondary.name} is "
            f"{quantize_2dp(better.secondary.raw_value or Decimal('0'))}% against the "
            f"{better.secondary.limit}% limit."
        )

    pending = [
        pair
        for pair in metrics.pairs
        if pair.primary.status == "pending" or pair.secondary.status == "pending"
    ]
    if pending:
        first = pending[0]
        settles = _settles_on(first)
        if settles:
            late = settles > request.decision_deadline.isoformat()
            parts.append(
                f"{first.pair.ad_id}'s pending result settles {settles}, "
                f"{'after' if late else 'before'} the "
                f"{request.decision_deadline.isoformat()} deadline."
            )
        else:
            parts.append(f"{first.pair.ad_id}'s result is still pending.")

    if plan.unallocated_usd:
        parts.append(
            f"{_money(plan.unallocated_usd)} stays unallocated "
            f"{_unallocated_reason(plan)}; a reopened cap or a settled pending "
            "result could change that."
        )

    if plan.allocations and not rejected and not pending and plan.policy != "option-plan-v1":
        parts.append(
            f"The funded placements stay {request.secondary_operator} the "
            f"{request.secondary_limit_pct}% {request.secondary_metric} limit."
        )
    if plan.allocations and plan.unallocated_usd == 0:
        parts.append("The full budget is committed.")

    test = next(
        (
            entry
            for entry in comparisons
            if entry.status == "proposed"
            and entry.estimated_cost_usd is not None
            and entry.available_for_test_usd is not None
        ),
        None,
    )
    if test is not None:
        cost = test.estimated_cost_usd
        available = test.available_for_test_usd
        if test.fits_budget:
            parts.append(
                f"The {_money(cost)} two-arm test fits the {_money(available)} left, "
                f"with {_money(available - cost)} to spare."
            )
        else:
            parts.append(
                f"The {_money(cost)} two-arm test is "
                f"{_money(cost - available)} short of the {_money(available)} left."
            )

    option_note = next(
        (note for note in plan.notes if note.startswith("option plan chose")), None
    )
    if option_note:
        parts.append(
            option_note[0].upper()
            + option_note[1:]
            + f". This stays within the {request.secondary_limit_pct}% rollout limit."
        )

    return " ".join(parts)
