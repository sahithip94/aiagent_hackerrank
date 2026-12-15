"""Deterministic A/B findings and proposed test designs.

An analyzed entry is emitted only for a comparison that Stage 4A qualified as
usable for this case: owned by the case, at cutoff, client-only and with every
arm settled. Its numbers come from the pooled arm records.

A proposed entry is emitted only when the request asks for a test or creative
idea. Arms, evidence and decision rule come from the case's own pairs and
secondary limit; cost fields appear only when the request states a price.
"""

from __future__ import annotations

import re
from decimal import Decimal

from orchestrate.data.bundle import CaseBundle
from orchestrate.metrics.models import (
    CaseMetrics,
    ComparisonEvidence,
    PairMetrics,
    quantize_2dp,
)

from orchestrate.allocation.models import AllocationPlan
from orchestrate.plan.creative import asks_for_creative
from orchestrate.plan.models import ComparisonEntry, CreativeRecommendation

_ARM_PRICE = re.compile(r"\$(\d+)\s+of media\s+(?:per arm|for each arm)", re.I)
_ARM_MINIMUM = re.compile(r"\$(\d+)-per-arm", re.I)
_SETUP_FEE = re.compile(r"one-time\s+\$(\d+)\s+setup fee", re.I)
_TEST_ASK = re.compile(
    r"(propose|recommend|draft|sketch|write|specify)[^.]{0,120}"
    r"(test|comparison|experiment)",
    re.I,
)


def asks_for_test(question: str) -> bool:
    """Return whether the request asks for a comparison or experiment."""
    return asks_for_creative(question) or bool(_TEST_ASK.search(question))


def format_money(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return "$" + format(value.normalize(), "f")


def _rate(numerator: int, denominator: int) -> Decimal:
    return Decimal(numerator) * 100 / Decimal(denominator)


def _finding(comparison: ComparisonEvidence, request) -> str:
    parts: list[str] = []
    for arm in comparison.arms:
        if arm.qualifying_outcomes is None:
            parts.append(f"{arm.arm_id}: outcome pending")
            continue
        text = (
            f"{arm.arm_id}: {format_money(arm.cost_per_outcome)} per outcome "
            f"from {arm.qualifying_outcomes} outcomes on "
            f"{format_money(arm.spend_usd)}"
        )
        if arm.secondary_denominator:
            raw = _rate(arm.secondary_numerator or 0, arm.secondary_denominator)
            passed = (
                raw <= request.secondary_limit_pct
                if request.secondary_operator == "<="
                else raw >= request.secondary_limit_pct
            )
            text += (
                f"; guardrail {arm.secondary_numerator}/{arm.secondary_denominator}"
                f" = {quantize_2dp(raw)}% "
                f"{'within' if passed else 'missed'} the "
                f"{request.secondary_limit_pct}% limit"
            )
        else:
            text += "; guardrail pending"
        parts.append(text)
    return ". ".join(parts) + "."


def _region(bundle: CaseBundle, pair: PairMetrics) -> str:
    for scope in bundle.scopes:
        if scope.scope_id == pair.pair.scope_id:
            return scope.region or scope.country
    return pair.pair.scope_id


def _focus_pair(metrics: CaseMetrics, plan: AllocationPlan) -> PairMetrics | None:
    rank = {
        allocation.pair: position
        for position, allocation in enumerate(plan.allocations)
    }
    ordered = sorted(
        metrics.pairs,
        key=lambda pair: (
            rank.get(pair.pair, len(rank)),
            pair.pair.scope_id,
            pair.pair.ad_id,
        ),
    )
    return ordered[0] if ordered else None


def _proposed(
    bundle: CaseBundle,
    metrics: CaseMetrics,
    plan: AllocationPlan,
    creative: tuple[CreativeRecommendation, ...],
) -> ComparisonEntry | None:
    if not asks_for_test(bundle.request.question):
        return None
    focus = _focus_pair(metrics, plan)
    if focus is None:
        return None
    alternative = next(
        (
            pair
            for pair in metrics.pairs
            if pair.pair != focus.pair and pair.primary.status == "confirmed"
        ),
        None,
    )
    if creative:
        element = creative[0].element
        arms = (
            f"A: current {focus.pair.ad_id} in {_region(bundle, focus)}",
            f"B: {focus.pair.ad_id} with {element}",
        )
        varied = (element,)
    elif (
        alternative is not None
        and alternative.pair.ad_id == focus.pair.ad_id
        and alternative.pair.scope_id != focus.pair.scope_id
    ):
        varied = ("placement",)
        arms = (
            f"A: {focus.pair.ad_id} in {_region(bundle, focus)}",
            f"B: {focus.pair.ad_id} in {_region(bundle, alternative)}",
        )
    elif alternative is not None:
        varied = ("creative",)
        arms = (
            f"A: current {focus.pair.ad_id} in {_region(bundle, focus)}",
            f"B: {alternative.pair.ad_id} in {_region(bundle, alternative)}",
        )
    else:
        varied = ("creative",)
        arms = (
            f"A: current {focus.pair.ad_id}",
            f"B: {focus.pair.ad_id} with one creative change",
        )
    request = bundle.request

    if request.objective == "cost_per_outcome":
        goal = "cost per outcome falls"
    elif request.objective == "net_value":
        goal = "net value per dollar rises"
    else:
        goal = "confirmed outcomes rise"
    decision_rule = (
        f"Switch if {goal} and the {request.secondary_metric} stays "
        f"{request.secondary_operator} {request.secondary_limit_pct}% after "
        "both arms settle."
    )

    arm_price: Decimal | None = None
    match = _ARM_PRICE.search(request.question) or _ARM_MINIMUM.search(
        request.question
    )
    if match:
        arm_price = Decimal(match.group(1))
    setup = _SETUP_FEE.search(request.question)
    setup_fee = Decimal(setup.group(1)) if setup else Decimal("0")
    estimated = arm_price * 2 + setup_fee if arm_price is not None else None

    return ComparisonEntry(
        status="proposed",
        comparison_id=None,
        arms=arms,
        varied=varied,
        held_fixed=("audience", "placement", "offer", "CTA", "spend per arm"),
        decision_rule=decision_rule,
        estimated_cost_usd=estimated,
        available_for_test_usd=plan.unallocated_usd if estimated is not None else None,
        fits_budget=(
            plan.unallocated_usd >= estimated if estimated is not None else None
        ),
    )


def _short(text: str, limit: int = 90) -> str:
    first = text.split(". ")[0].strip()
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "\u2026"


def _varied(group) -> tuple[str, ...]:
    if group is None:
        return ()
    text = " ".join(group.changed_element).lower()
    if "video" in text and "text" in text:
        return ("video attached versus text only",)
    return tuple(dict.fromkeys(_short(item) for item in group.changed_element))


_FIXED_LABELS = (
    ("copy", ("copy",)),
    ("CTA", ("cta",)),
    ("offer", ("offer",)),
    ("audience", ("audience",)),
    ("placement", ("placement",)),
    ("delivery dates", ("delivery date",)),
    ("spend", ("spend",)),
)


def _held_fixed(group) -> tuple[str, ...]:
    if group is None:
        return ()
    text = " ".join(group.held_fixed).lower()
    labels = tuple(
        label for label, needles in _FIXED_LABELS if any(n in text for n in needles)
    )
    return labels or tuple(dict.fromkeys(_short(item) for item in group.held_fixed))


def comparison_entries(
    bundle: CaseBundle,
    metrics: CaseMetrics,
    plan: AllocationPlan,
    creative: tuple[CreativeRecommendation, ...],
) -> tuple[ComparisonEntry, ...]:
    """Analyzed findings first, then at most one proposed design."""
    groups = {group.comparison_id: group for group in bundle.comparisons}
    entries: list[ComparisonEntry] = []
    for comparison in metrics.comparisons:
        if comparison.status != "usable":
            continue
        group = groups.get(comparison.comparison_id)
        entries.append(
            ComparisonEntry(
                status="analyzed",
                comparison_id=comparison.comparison_id,
                arms=tuple(arm.arm_id for arm in comparison.arms),
                varied=_varied(group),
                held_fixed=_held_fixed(group),
                finding=_finding(comparison, bundle.request),
            )
        )
    proposed = _proposed(bundle, metrics, plan, creative)
    if proposed is not None:
        entries.append(proposed)
    return tuple(entries)
