"""Assemble one :class:`AllocationPlan` from a bundle and its Stage 4A metrics.

This is the only public entry point of the allocation layer. It never ranks
campaigns, never allocates more than the request budget, and never writes
narrative fields: those belong to Stage 4C.
"""

from __future__ import annotations

from decimal import Decimal

from orchestrate.data.bundle import CaseBundle
from orchestrate.metrics.case import build_case_metrics
from orchestrate.metrics.models import CaseMetrics, PairKey, quantize_2dp
from orchestrate.metrics.objectives import (
    FAMILY_MAX_OPTION_PLAN,
    FAMILY_MAX_PROJECTION,
    FAMILY_NET_PROJECTION,
    family,
)
from orchestrate.metrics.question import parse_question

from orchestrate.allocation.caps import cap_note, cap_selection
from orchestrate.allocation.models import (
    Allocation,
    AllocationPlan,
    SkipRecord,
)
from orchestrate.allocation.options import UnparsedOptionPlan, parse_option_plan
from orchestrate.allocation.policy import (
    block_allocate,
    choose_option,
    greedy_allocate,
)

POLICY_GREEDY = "greedy-v1"
POLICY_BLOCK = "block-v1"
POLICY_OPTION_PLAN = "option-plan-v1"
POLICY_OPTION_PLAN_UNPARSED = "option-plan-unparsed"


def build_allocation(
    bundle: CaseBundle, metrics: CaseMetrics | None = None
) -> AllocationPlan:
    """Allocate the request budget over the candidate pairs.

    ``metrics`` may be supplied when the caller already built it; otherwise it
    is computed from the bundle. Passing the 4A result in keeps this layer a
    pure consumer of the metric decisions.
    """
    if metrics is None:
        metrics = build_case_metrics(bundle)
    request = bundle.request
    facts = parse_question(request.question)
    objective_family = family(request, facts)
    scopes = {scope.scope_id: scope for scope in bundle.scopes}

    caps = {}
    for pair in metrics.pairs:
        scope = scopes.get(pair.pair.scope_id)
        limits = tuple(
            row
            for row in bundle.ad_limits
            if row.scope_id == pair.pair.scope_id and row.ad_id == pair.pair.ad_id
        )
        caps[pair.pair] = cap_selection(
            limits,
            pair=pair.pair,
            scope_cap_usd=scope.max_spend_usd if scope is not None else None,
            as_of=request.as_of,
        )

    notes: list[str] = [
        note for selection in caps.values() if (note := cap_note(selection))
    ]

    if objective_family == FAMILY_MAX_OPTION_PLAN:
        allocations, skips, unallocated, policy, option_notes = _option_plan(
            bundle, metrics, caps
        )
        notes.extend(option_notes)
    elif objective_family in (FAMILY_MAX_PROJECTION, FAMILY_NET_PROJECTION):
        allocations, skips, unallocated = block_allocate(
            metrics.pairs,
            caps,
            objective=request.objective,
            budget=request.budget_usd,
        )
        policy = POLICY_BLOCK
    else:
        allocations, skips, unallocated = greedy_allocate(
            metrics.pairs,
            caps,
            objective=request.objective,
            budget=request.budget_usd,
        )
        policy = POLICY_GREEDY

    total = sum(
        (allocation.amount_usd for allocation in allocations), Decimal("0")
    )
    if total + unallocated != request.budget_usd:
        raise ValueError(
            "allocation invariant broken for "
            f"{request.case_id}: {total} + {unallocated} != {request.budget_usd}"
        )
    if len({allocation.pair for allocation in allocations}) != len(allocations):
        raise ValueError(f"duplicate allocation pair for {request.case_id}")
    if any(allocation.amount_usd <= 0 for allocation in allocations):
        raise ValueError(f"non-positive allocation for {request.case_id}")

    return AllocationPlan(
        case_id=request.case_id,
        objective=request.objective,
        budget_usd=request.budget_usd,
        allocations=allocations,
        unallocated_usd=unallocated,
        skips=skips,
        policy=policy,
        notes=tuple(notes),
    )


def _option_plan(
    bundle: CaseBundle,
    metrics: CaseMetrics,
    caps,
) -> tuple[
    tuple[Allocation, ...],
    tuple[SkipRecord, ...],
    Decimal,
    str,
    tuple[str, ...],
]:
    request = bundle.request
    plan = parse_option_plan(
        request.question,
        scopes=[scope for scope in bundle.scopes if scope.eligible],
        client_ad_ids=frozenset(ad.ad_id for ad in bundle.client_ads),
        candidate_pairs=frozenset(
            (pair.pair.ad_id, pair.pair.scope_id) for pair in metrics.pairs
        ),
    )
    if isinstance(plan, UnparsedOptionPlan):
        return (
            (),
            tuple(
                SkipRecord(pair.pair, "option_plan_unparsed", plan.reason)
                for pair in metrics.pairs
            ),
            request.budget_usd,
            POLICY_OPTION_PLAN_UNPARSED,
            (f"option plan unparsed: {plan.reason}",),
        )

    ad_caps = {key: selection.ad_cap_usd for key, selection in caps.items()}
    scope_caps = {scope.scope_id: scope.max_spend_usd for scope in bundle.scopes}
    choice, option_notes = choose_option(
        plan,
        budget=request.budget_usd,
        ad_caps=ad_caps,
        scope_caps=scope_caps,
    )
    if choice is None:
        return (
            (),
            tuple(
                SkipRecord(pair.pair, "option_plan_infeasible")
                for pair in metrics.pairs
            ),
            request.budget_usd,
            POLICY_OPTION_PLAN,
            option_notes,
        )

    allocations = tuple(
        Allocation(
            pair=PairKey(ad_id=component.ad_id, scope_id=scope_id),
            amount_usd=component.spend_usd,
            rank=rank,
            binding="option_plan",
            ad_cap_usd=ad_caps.get(PairKey(component.ad_id, scope_id)),
            scope_cap_usd=scope_caps.get(scope_id),
        )
        for rank, (component, scope_id) in enumerate(choice.components, start=1)
    )
    chosen = {allocation.pair for allocation in allocations}
    skips = tuple(
        SkipRecord(pair.pair, "option_plan_not_selected")
        for pair in metrics.pairs
        if pair.pair not in chosen
    )
    notes = (
        *option_notes,
        f"option plan chose {'+'.join(choice.names)}: "
        f"{choice.orders} orders, {choice.uninstalls}/{choice.installs} "
        f"= {quantize_2dp(choice.rollout_rate)}% rollout",
    )
    return (
        allocations,
        skips,
        request.budget_usd - choice.spend_usd,
        POLICY_OPTION_PLAN,
        notes,
    )
