"""Unit tests for ranking, greedy allocation, blocks and option choice."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from orchestrate.allocation.models import AdCapRow, CapSelection
from orchestrate.allocation.policy import (
    block_allocate,
    greedy_allocate,
    ineligibility_reason,
    rank_key,
)
from orchestrate.metrics.models import (
    CONFIRMED,
    PENDING,
    PROJECTED,
    PairKey,
    PairMetrics,
    MetricValue,
    SecondaryValue,
    AdLimitSelection,
    AdLimitAudit,
)


def pair(
    ad: str,
    scope: str,
    *,
    primary: str | None = "10",
    spend: str = "100",
    primary_status: str = CONFIRMED,
    guardrail_status: str = CONFIRMED,
    meets: bool | None = True,
    reservation: str | None = None,
) -> PairMetrics:
    value = Decimal(primary) if primary is not None else None
    limit = None
    if reservation is not None:
        limit = AdLimitSelection(
            ad_id=ad,
            scope_id=scope,
            chosen=AdLimitAudit(
                limit_id=f"limit_{ad}",
                max_spend_usd=Decimal(reservation),
                remaining_capacity=None,
                effective_on=date(2026, 1, 1),
                reported_on=date(2026, 1, 1),
                visible=True,
                labels=("signed_indivisible",),
                matched_text=("Signed indivisible booking",),
                disposition="candidate",
            ),
            status="resolved",
            rows=(),
            reservation_usd=Decimal(reservation),
            contribution_usd=None,
            resolved_by="test",
        )
    return PairMetrics(
        pair=PairKey(ad_id=ad, scope_id=scope),
        spend_usd=Decimal(spend),
        qualifying_outcomes=int(value) if value is not None else None,
        primary=MetricValue("cost_per_outcome", value, "USD", primary_status),
        secondary=SecondaryValue(
            "rate",
            Decimal("5"),
            Decimal("5"),
            "percent",
            guardrail_status,
            "<=",
            10,
            meets,
            1,
            20,
            7,
        ),
        evidence_ids=("delivery_1",),
        outcome_evidence=(),
        secondary_evidence=(),
        settled_outcome_subtotal=int(value) if value is not None else 0,
        settled_secondary_numerator=1,
        settled_secondary_denominator=20,
        ad_limit=limit,
    )


def cap(ad: str, scope: str, *, ad_cap: str | None = None, scope_cap: str | None = None) -> CapSelection:
    return CapSelection(
        pair=PairKey(ad, scope),
        ad_cap_usd=Decimal(ad_cap) if ad_cap is not None else None,
        scope_cap_usd=Decimal(scope_cap) if scope_cap is not None else None,
        rows=(),
    )


def caps_for(*pairs: PairMetrics, **limits):
    return {
        p.pair: cap(
            p.pair.ad_id,
            p.pair.scope_id,
            ad_cap=limits.get("ad_cap"),
            scope_cap=limits.get("scope_cap"),
        )
        for p in pairs
    }


def test_rank_cost_is_ascending():
    first = pair("ad_1", "scope_1", primary="5")
    second = pair("ad_2", "scope_1", primary="10")
    assert sorted([second, first], key=lambda p: rank_key(p, "cost_per_outcome"))[0] is first


def test_rank_net_value_is_per_dollar():
    efficient = pair("ad_1", "scope_1", primary="300", spend="100")   # 3.0 per dollar
    rich = pair("ad_2", "scope_1", primary="400", spend="200")        # 2.0 per dollar
    assert sorted([rich, efficient], key=lambda p: rank_key(p, "net_value"))[0] is efficient


def test_rank_ties_break_on_scope_then_ad():
    a = pair("ad_2", "scope_1", primary="5")
    b = pair("ad_1", "scope_2", primary="5")
    assert sorted([b, a], key=lambda p: rank_key(p, "cost_per_outcome"))[0] is a


def test_greedy_respects_shared_scope_cap():
    first = pair("ad_1", "scope_1", primary="5")
    second = pair("ad_2", "scope_1", primary="6")
    caps = caps_for(first, second, scope_cap="70")
    allocations, skips, unallocated = greedy_allocate(
        (first, second), caps, objective="cost_per_outcome", budget=Decimal("100")
    )
    assert [(a.pair.ad_id, a.amount_usd) for a in allocations] == [("ad_1", Decimal("70"))]
    assert skips[0].reason == "scope_cap_exhausted"
    assert unallocated == Decimal("30")


def test_greedy_respects_ad_cap_and_budget():
    first = pair("ad_1", "scope_1", primary="5")
    second = pair("ad_2", "scope_2", primary="6")
    caps = {
        first.pair: cap("ad_1", "scope_1", ad_cap="30"),
        second.pair: cap("ad_2", "scope_2"),
    }
    allocations, _, unallocated = greedy_allocate(
        (first, second), caps, objective="cost_per_outcome", budget=Decimal("50")
    )
    assert [(a.pair.ad_id, a.amount_usd, a.binding) for a in allocations] == [
        ("ad_1", Decimal("30"), "ad_cap"),
        ("ad_2", Decimal("20"), "budget"),
    ]
    assert unallocated == Decimal("0")


def test_pending_and_failing_pairs_are_skipped():
    pending = pair("ad_1", "scope_1", primary_status=PENDING)
    failing = pair("ad_2", "scope_1", meets=False)
    pending_guard = pair("ad_3", "scope_1", guardrail_status=PENDING, meets=None)
    projected = pair("ad_4", "scope_1", primary_status=PROJECTED)
    assert ineligibility_reason(pending) == "pending_primary"
    assert ineligibility_reason(failing) == "guardrail_failed"
    assert ineligibility_reason(pending_guard) == "pending_guardrail"
    assert ineligibility_reason(projected) == "projected_primary"
    allocations, skips, unallocated = greedy_allocate(
        (pending, failing, pending_guard, projected),
        caps_for(pending, failing, pending_guard, projected),
        objective="cost_per_outcome",
        budget=Decimal("100"),
    )
    assert allocations == ()
    assert len(skips) == 4
    assert unallocated == Decimal("100")


def test_zero_caps_are_skipped():
    zero_ad = pair("ad_1", "scope_1")
    zero_scope = pair("ad_2", "scope_2")
    caps = {
        zero_ad.pair: cap("ad_1", "scope_1", ad_cap="0"),
        zero_scope.pair: cap("ad_2", "scope_2", scope_cap="0"),
    }
    allocations, skips, _ = greedy_allocate(
        (zero_ad, zero_scope), caps, objective="cost_per_outcome", budget=Decimal("100")
    )
    assert allocations == ()
    assert [skip.reason for skip in skips] == ["zero_ad_cap", "zero_scope_cap"]


def test_block_books_exactly_one_reservation():
    small = pair("ad_1", "scope_1", primary="7", primary_status=PROJECTED, reservation="50")
    large = pair("ad_2", "scope_1", primary="11", primary_status=PROJECTED, reservation="80")
    caps = {
        small.pair: cap("ad_1", "scope_1", ad_cap="50", scope_cap="200"),
        large.pair: cap("ad_2", "scope_1", ad_cap="80", scope_cap="200"),
    }
    allocations, skips, unallocated = block_allocate(
        (small, large), caps, objective="max_confirmed_outcomes", budget=Decimal("100")
    )
    assert [(a.pair.ad_id, a.amount_usd, a.binding) for a in allocations] == [
        ("ad_2", Decimal("80"), "block")
    ]
    assert unallocated == Decimal("20")
    assert any(skip.reason == "block_not_selected" for skip in skips)


def test_block_net_value_requires_positive_value():
    negative = pair("ad_1", "scope_1", primary="-5", primary_status=PROJECTED, reservation="50")
    caps = {negative.pair: cap("ad_1", "scope_1", ad_cap="50", scope_cap="100")}
    allocations, skips, unallocated = block_allocate(
        (negative,), caps, objective="net_value", budget=Decimal("100")
    )
    assert allocations == ()
    assert skips[0].reason == "block_not_positive"
    assert unallocated == Decimal("100")


def test_block_requires_cap_agreement():
    blocked = pair("ad_1", "scope_1", primary="9", primary_status=PROJECTED, reservation="50")
    caps = {blocked.pair: cap("ad_1", "scope_1", ad_cap="40", scope_cap="100")}
    allocations, skips, _ = block_allocate(
        (blocked,), caps, objective="max_confirmed_outcomes", budget=Decimal("100")
    )
    assert allocations == ()
    assert skips[0].reason == "block_cap_conflict"
