"""Allocation policy: ranking, greedy filling, indivisible blocks, options.

The greedy rule is reverse-engineered from the 37 worked sample answers and
reproduces all 59 of their allocation entries exactly:

1. keep pairs whose primary metric is confirmed and whose guardrail passes,
2. rank by the objective (cost ascending, net value per dollar descending,
   confirmed count descending), breaking ties by ``(scope_id, ad_id)``,
3. fill each pair with ``min(ad cap, remaining scope cap, remaining budget)``.

Projection blocks and fixed option plans are handled separately; they are
never fed into the greedy queue.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from orchestrate.metrics.models import (
    PENDING,
    PROJECTED,
    UNAVAILABLE,
    PairKey,
    PairMetrics,
)

from orchestrate.allocation.models import Allocation, CapSelection, SkipRecord
from orchestrate.allocation.options import OptionComponent, OptionPlan


def ineligibility_reason(pair: PairMetrics) -> str | None:
    """Return why a pair cannot be funded, or ``None`` when it can.

    Pending and unavailable evidence never becomes a candidate. A projected
    value is deliberately rejected here: it is only usable inside its block
    family, never as an ordinary greedy candidate.
    """
    if pair.primary.status == PENDING:
        return "pending_primary"
    if pair.primary.status == UNAVAILABLE:
        return "unavailable_primary"
    if pair.primary.status == PROJECTED:
        return "projected_primary"
    if pair.secondary.status == PENDING:
        return "pending_guardrail"
    if pair.secondary.status == UNAVAILABLE:
        return "unavailable_guardrail"
    if pair.secondary.meets_limit is False:
        return "guardrail_failed"
    if pair.secondary.meets_limit is None:
        return "guardrail_unresolved"
    return None


def rank_key(pair: PairMetrics, objective: str) -> tuple:
    """Sort key for the greedy queue (ascending).

    The objective key comes first; ``(scope_id, ad_id)`` is the approved
    deterministic tie-breaker.
    """
    value = pair.primary.value
    assert value is not None  # only confirmed pairs are ranked
    if objective == "cost_per_outcome":
        objective_key = value
    elif objective == "net_value":
        efficiency = value / pair.spend_usd if pair.spend_usd else Decimal("0")
        objective_key = -efficiency
    else:
        objective_key = -value
    return (objective_key, pair.pair.scope_id, pair.pair.ad_id)


def _binding(amount: Decimal, ad_cap: Decimal | None, scope_left: Decimal | None, budget: Decimal) -> str:
    if ad_cap is not None and ad_cap == amount:
        return "ad_cap"
    if scope_left is not None and scope_left == amount:
        return "scope_cap"
    return "budget"


def greedy_allocate(
    pairs: Iterable[PairMetrics],
    caps: Mapping[PairKey, CapSelection],
    *,
    objective: str,
    budget: Decimal,
) -> tuple[tuple[Allocation, ...], tuple[SkipRecord, ...], Decimal]:
    """Rank and fill pairs; return allocations, skips and the unallocated amount."""
    remaining = budget
    scope_left: dict[str, Decimal | None] = {}
    skips: list[SkipRecord] = []
    eligible: list[PairMetrics] = []

    for pair in pairs:
        reason = ineligibility_reason(pair)
        cap = caps[pair.pair]
        if reason is None and cap.ad_cap_usd is not None and cap.ad_cap_usd <= 0:
            reason = "zero_ad_cap"
        if reason is None and cap.scope_cap_usd is not None and cap.scope_cap_usd <= 0:
            reason = "zero_scope_cap"
        if reason is not None:
            skips.append(SkipRecord(pair.pair, reason))
        else:
            eligible.append(pair)

    eligible.sort(key=lambda pair: rank_key(pair, objective))

    allocations: list[Allocation] = []
    for rank, pair in enumerate(eligible, start=1):
        cap = caps[pair.pair]
        if pair.pair.scope_id not in scope_left:
            scope_left[pair.pair.scope_id] = cap.scope_cap_usd
        left = scope_left[pair.pair.scope_id]

        if remaining <= 0:
            skips.append(SkipRecord(pair.pair, "budget_exhausted"))
            continue
        if left is not None and left <= 0:
            skips.append(SkipRecord(pair.pair, "scope_cap_exhausted"))
            continue

        bounds = [
            value
            for value in (cap.ad_cap_usd, left, remaining)
            if value is not None
        ]
        amount = min(bounds)
        if amount <= 0:
            skips.append(SkipRecord(pair.pair, "no_cap_available"))
            continue

        allocations.append(
            Allocation(
                pair=pair.pair,
                amount_usd=amount,
                rank=rank,
                binding=_binding(amount, cap.ad_cap_usd, left, remaining),
                ad_cap_usd=cap.ad_cap_usd,
                scope_cap_usd=cap.scope_cap_usd,
            )
        )
        remaining -= amount
        if left is not None:
            scope_left[pair.pair.scope_id] = left - amount

    return tuple(allocations), tuple(skips), remaining


def block_allocate(
    pairs: Iterable[PairMetrics],
    caps: Mapping[PairKey, CapSelection],
    *,
    objective: str,
    budget: Decimal,
) -> tuple[tuple[Allocation, ...], tuple[SkipRecord, ...], Decimal]:
    """Book at most one complete indivisible block at its exact reservation.

    Every check (guardrail, resolved reservation, ad cap agreement, scope cap,
    budget) must pass before a block is booked. The block is never prorated.
    """
    skips: list[SkipRecord] = []
    eligible: list[PairMetrics] = []

    for pair in pairs:
        if pair.primary.status != PROJECTED:
            skips.append(SkipRecord(pair.pair, "not_projected"))
            continue
        if pair.secondary.meets_limit is not True:
            reason = (
                "pending_guardrail"
                if pair.secondary.status == PENDING
                else "guardrail_failed"
                if pair.secondary.meets_limit is False
                else "guardrail_unresolved"
            )
            skips.append(SkipRecord(pair.pair, reason))
            continue
        if (
            pair.ad_limit is None
            or pair.ad_limit.status != "resolved"
            or pair.ad_limit.reservation_usd is None
        ):
            skips.append(SkipRecord(pair.pair, "reservation_unresolved"))
            continue
        reservation = pair.ad_limit.reservation_usd
        cap = caps[pair.pair]
        if cap.ad_cap_usd is not None and cap.ad_cap_usd != reservation:
            skips.append(
                SkipRecord(
                    pair.pair,
                    "block_cap_conflict",
                    f"effective ad cap {cap.ad_cap_usd} != reservation {reservation}",
                )
            )
            continue
        if cap.scope_cap_usd is not None and cap.scope_cap_usd < reservation:
            skips.append(SkipRecord(pair.pair, "block_exceeds_scope_cap"))
            continue
        if budget < reservation:
            skips.append(SkipRecord(pair.pair, "block_exceeds_budget"))
            continue
        if objective == "net_value" and (
            pair.primary.value is None or pair.primary.value <= 0
        ):
            skips.append(SkipRecord(pair.pair, "block_not_positive"))
            continue
        eligible.append(pair)

    if not eligible:
        return (), tuple(skips), budget

    best = sorted(
        eligible,
        key=lambda pair: (
            -pair.primary.value,
            pair.pair.scope_id,
            pair.pair.ad_id,
        ),
    )[0]
    reservation = best.ad_limit.reservation_usd
    cap = caps[best.pair]
    allocations = (
        Allocation(
            pair=best.pair,
            amount_usd=reservation,
            rank=1,
            binding="block",
            ad_cap_usd=cap.ad_cap_usd,
            scope_cap_usd=cap.scope_cap_usd,
        ),
    )
    for pair in eligible:
        if pair.pair != best.pair:
            skips.append(
                SkipRecord(
                    pair.pair,
                    "block_not_selected",
                    f"projected {pair.primary.value} < {best.primary.value}",
                )
            )
    return allocations, tuple(skips), budget - reservation


@dataclass(frozen=True, slots=True)
class OptionChoice:
    """A feasible set of booking options and its aggregate projections."""

    names: tuple[str, ...]
    components: tuple[tuple[OptionComponent, str], ...]  # component + scope ID
    orders: int
    installs: int
    uninstalls: int
    spend_usd: Decimal
    rollout_rate: Decimal
    market_rates: tuple[tuple[str, Decimal], ...]


def choose_option(
    plan: OptionPlan,
    *,
    budget: Decimal,
    ad_caps: Mapping[PairKey, Decimal | None],
    scope_caps: Mapping[str, Decimal | None],
) -> tuple[OptionChoice | None, tuple[str, ...]]:
    """Enumerate option subsets, keep the feasible ones, return the best.

    Constraints: each option at most once, the bundle excludes the standalone
    options it overlaps, the budget, the ad caps, the shared scope caps, the
    rollout secondary limit and (when present) the per-market cap.

    Returns ``(choice, notes)``. ``choice`` is ``None`` when nothing is
    feasible. Ordering is deterministic: most orders, then least spend, then
    option names.
    """
    options = plan.options
    feasible: list[tuple[int, Decimal, tuple[str, ...], tuple[OptionComponent, ...], int, int, Decimal]] = []

    for mask in range(1, 1 << len(options)):
        subset = tuple(options[index] for index in range(len(options)) if mask & (1 << index))
        names = {option.name for option in subset}
        if any(option.overlaps and names & set(option.overlaps) for option in subset):
            continue
        components = tuple(
            component for option in subset for component in option.components
        )
        spend = sum((component.spend_usd for component in components), Decimal("0"))
        if spend > budget:
            continue

        per_scope: dict[str, Decimal] = defaultdict(Decimal)
        per_city_installs: dict[str, int] = defaultdict(int)
        per_city_uninstalls: dict[str, int] = defaultdict(int)
        infeasible = False
        for component in components:
            scope_id = plan.scope_for(component.city)
            if scope_id is None:
                infeasible = True
                break
            ad_cap = ad_caps.get(PairKey(component.ad_id, scope_id))
            if ad_cap is not None and component.spend_usd > ad_cap:
                infeasible = True
                break
            per_scope[scope_id] += component.spend_usd
            per_city_installs[component.city] += component.installs
            per_city_uninstalls[component.city] += component.uninstalls
        if infeasible:
            continue
        for scope_id, used in per_scope.items():
            scope_cap = scope_caps.get(scope_id)
            if scope_cap is not None and used > scope_cap:
                infeasible = True
                break
        if infeasible:
            continue

        installs = sum(per_city_installs.values())
        uninstalls = sum(per_city_uninstalls.values())
        if installs == 0:
            continue
        rollout_rate = Decimal(uninstalls) * 100 / Decimal(installs)
        if rollout_rate > plan.rollout_limit_pct:
            continue
        market_rates = tuple(
            sorted(
                (
                    city,
                    Decimal(per_city_uninstalls[city])
                    * 100
                    / Decimal(per_city_installs[city]),
                )
                for city in per_city_installs
                if per_city_installs[city]
            )
        )
        if plan.market_limit_pct is not None and any(
            rate > plan.market_limit_pct for _, rate in market_rates
        ):
            continue
        orders = sum(component.orders for component in components)
        feasible.append(
            (
                orders,
                spend,
                tuple(sorted(names)),
                components,
                installs,
                uninstalls,
                rollout_rate,
            )
        )

    if not feasible:
        return None, ("no option subset satisfies budget, caps and guardrails",)

    feasible.sort(key=lambda item: (-item[0], item[1], item[2]))
    best = feasible[0]
    choice = OptionChoice(
        names=best[2],
        components=tuple(
            (component, plan.scope_for(component.city)) for component in best[3]
        ),
        orders=best[0],
        installs=best[4],
        uninstalls=best[5],
        spend_usd=best[1],
        rollout_rate=best[6],
        market_rates=tuple(
            sorted(
                (
                    city,
                    Decimal(
                        sum(
                            component.uninstalls
                            for component in best[3]
                            if component.city == city
                        )
                    )
                    * 100
                    / Decimal(
                        sum(
                            component.installs
                            for component in best[3]
                            if component.city == city
                        )
                    ),
                )
                for city in {component.city for component in best[3]}
            )
        ),
    )
    notes = [
        "option subsets feasible: "
        + ", ".join(
            "+".join(item[2]) + f" ({item[0]} orders, ${item[1]})"
            for item in feasible
        )
    ]
    return choice, tuple(notes)
