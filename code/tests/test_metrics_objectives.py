"""Unit tests for objective formulas, ad-limit selection and the guardrail."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from orchestrate.data.models import AdLimit, MarketingRequest
from orchestrate.metrics.models import (
    AMBIGUOUS,
    CONFIRMED,
    PENDING,
    PROJECTED,
    UNAVAILABLE,
    quantize_2dp,
)
from orchestrate.metrics.objectives import (
    limit_selection,
    primary_value,
    secondary_value,
)
from orchestrate.metrics.question import parse_question


def request(
    *,
    objective: str = "cost_per_outcome",
    as_of: str = "2026-01-10",
    outcome_value: str | None = None,
    incentive: str | None = None,
    secondary_limit: int = 10,
    secondary_operator: str = "<=",
) -> MarketingRequest:
    return MarketingRequest(
        case_id="case_x",
        campaign_id="campaign_x",
        question="",
        as_of=date.fromisoformat(as_of),
        decision_deadline=date(2026, 1, 12),
        budget_usd=Decimal("100"),
        objective=objective,
        success_event="success",
        outcome_value_usd=Decimal(outcome_value) if outcome_value else None,
        incentive_cost_usd=Decimal(incentive) if incentive else None,
        secondary_metric="rate",
        secondary_operator=secondary_operator,
        secondary_limit_pct=secondary_limit,
    )


def ad_limit(
    limit_id: str,
    *,
    reason: str,
    max_spend: str = "150",
    effective: str = "2026-01-01",
    reported: str | None = None,
) -> AdLimit:
    return AdLimit(
        limit_id=limit_id,
        scope_id="scope_1",
        ad_id="ad_1",
        max_spend_usd=Decimal(max_spend),
        remaining_capacity=None,
        effective_on=date.fromisoformat(effective),
        reported_on=date.fromisoformat(reported or effective),
        reason=reason,
    )


def primary(**overrides):
    arguments = dict(
        ad_id="ad_1",
        facts=parse_question(""),
        spend_usd=Decimal("72"),
        settled_subtotal=12,
        pending=False,
        missing=False,
        limit=None,
    )
    arguments.update(overrides)
    return primary_value(arguments.pop("request", request()), **arguments)


def test_quantize_uses_half_even():
    assert quantize_2dp(Decimal("12.125")) == Decimal("12.12")
    assert quantize_2dp(Decimal("12.625")) == Decimal("12.62")
    assert quantize_2dp(Decimal("12.135")) == Decimal("12.14")
    assert quantize_2dp(Decimal("-0.001")) == Decimal("0.00")


def test_cost_per_outcome_is_spend_over_count():
    value = primary()
    assert value.name == "cost_per_outcome"
    assert value.value == Decimal("6.00")
    assert value.unit == "USD"
    assert value.status == CONFIRMED


def test_cost_per_outcome_pending_is_not_zero():
    value = primary(pending=True, settled_subtotal=4)
    assert value.value is None
    assert value.status == PENDING


def test_cost_per_outcome_zero_count_is_unavailable():
    value = primary(settled_subtotal=0)
    assert value.value is None
    assert value.status == UNAVAILABLE


def test_max_confirmed_outcomes_zero_is_a_real_answer():
    value = primary(request=request(objective="max_confirmed_outcomes"), settled_subtotal=0)
    assert value.name == "max_confirmed_outcomes"
    assert value.value == Decimal("0")
    assert value.status == CONFIRMED


def _signed_block(*, contribution: str | None = None) -> AdLimit:
    if contribution is None:
        reason = (
            "Signed indivisible booking for the next flight: $150 total, one "
            "market and ad. This is the full block price, not a per-arm test fee."
        )
    else:
        reason = (
            "Signed account finance terms for this full $135 booking. "
            f"Contribution is ${contribution} per qualifying order, after "
            "merchandise and fulfillment costs and before the per-order "
            "incentive. Use these terms for this reservation only."
        )
    return ad_limit("limit_1", reason=reason, max_spend="135" if contribution else "150")


def test_limit_selection_prefers_agreed_signed_row():
    rows = (
        ad_limit("provisional", reason="Earlier provisional booking quote. The signed quote supersedes it.", max_spend="156", effective="2025-12-20"),
        _signed_block(),
    )
    selection = limit_selection(
        rows, request=request(as_of="2026-01-10"), ad_id="ad_1", scope_id="scope_1"
    )
    assert selection.status == "resolved"
    assert selection.chosen.limit_id == "limit_1"
    assert selection.reservation_usd == Decimal("150")


def test_limit_selection_is_ambiguous_without_a_signed_row():
    rows = (ad_limit("mystery", reason="New finance wording nobody classified."),)
    selection = limit_selection(
        rows, request=request(as_of="2026-01-10"), ad_id="ad_1", scope_id="scope_1"
    )
    assert selection.status == "ambiguous"
    assert selection.chosen is None


def test_limit_selection_is_ambiguous_when_latest_is_not_signed():
    rows = (
        _signed_block(),
        ad_limit(
            "next_cycle",
            reason="Next-cycle finance revision: contribution $11.45 before incentive. Not approved for the current booking.",
            effective="2026-01-05",
        ),
    )
    selection = limit_selection(
        rows, request=request(as_of="2026-01-10"), ad_id="ad_1", scope_id="scope_1"
    )
    assert selection.status == "ambiguous"


def test_limit_selection_ignores_rows_after_cutoff():
    rows = (
        _signed_block(),
        ad_limit(
            "later",
            reason="Next-cycle finance revision: contribution $11.45. Not approved for the current booking.",
            effective="2026-01-20",
        ),
    )
    selection = limit_selection(
        rows, request=request(as_of="2026-01-10"), ad_id="ad_1", scope_id="scope_1"
    )
    assert selection.status == "resolved"


def test_max_projection_rounds_down():
    selection = limit_selection(
        (_signed_block(),),
        request=request(objective="max_confirmed_outcomes", as_of="2026-01-10"),
        ad_id="ad_1",
        scope_id="scope_1",
    )
    value = primary(
        request=request(objective="max_confirmed_outcomes"),
        facts=parse_question("Round the projected count down."),
        spend_usd=Decimal("1453.08"),
        settled_subtotal=108,
        limit=selection,
    )
    assert value.value == Decimal("11")
    assert value.unit == "count"
    assert value.status == PROJECTED


def test_net_value_plain_subtracts_spend():
    value = primary(
        request=request(objective="net_value", outcome_value="26"),
        spend_usd=Decimal("58"),
        settled_subtotal=19,
    )
    assert value.value == Decimal("436.00")
    assert value.status == CONFIRMED


def test_net_value_per_unit_uses_coordinated_terms():
    question = (
        "The signed contribution terms published and effective on 2026-12-15 "
        "are $22 per qualifying unit for ad_09 and $25 for ad_11."
    )
    value = primary(
        request=request(objective="net_value"),
        facts=parse_question(question),
        ad_id="ad_09",
        spend_usd=Decimal("1340.64"),
        settled_subtotal=280,
    )
    assert value.value == Decimal("6160.00")


def test_net_value_projection_uses_reservation_and_incentive():
    selection = limit_selection(
        (_signed_block(contribution="9.20"),),
        request=request(objective="net_value", as_of="2026-01-10", incentive="0.55"),
        ad_id="ad_1",
        scope_id="scope_1",
    )
    assert selection.contribution_usd == Decimal("9.20")
    value = primary(
        request=request(objective="net_value", incentive="0.55"),
        spend_usd=Decimal("1024.2"),
        settled_subtotal=160,
        limit=selection,
    )
    assert value.value == Decimal("46.65")
    assert value.status == PROJECTED


def test_secondary_compares_full_precision_not_rounded_value():
    lower = secondary_value(
        request(secondary_limit=12),
        numerator=12004,
        denominator=100000,
        pending=False,
        missing=False,
        window_days=7,
    )
    assert lower.value == Decimal("12.00")
    assert lower.meets_limit is False  # 12.004 > 12, although it displays as 12.00

    upper = secondary_value(
        request(secondary_limit=12, secondary_operator=">="),
        numerator=11996,
        denominator=100000,
        pending=False,
        missing=False,
        window_days=7,
    )
    assert upper.value == Decimal("12.00")
    assert upper.meets_limit is False  # 11.996 < 12, although it displays as 12.00


def test_secondary_status_semantics():
    pending = secondary_value(
        request(), numerator=0, denominator=0, pending=True, missing=False, window_days=7
    )
    assert pending.status == PENDING
    assert pending.meets_limit is None

    zero_denominator = secondary_value(
        request(), numerator=0, denominator=0, pending=False, missing=False, window_days=7
    )
    assert zero_denominator.status == UNAVAILABLE

    missing = secondary_value(
        request(), numerator=0, denominator=0, pending=False, missing=True, window_days=7
    )
    assert missing.status == UNAVAILABLE


def test_secondary_limit_check_uses_request_operator():
    passed = secondary_value(
        request(secondary_limit=10),
        numerator=3,
        denominator=25,
        pending=False,
        missing=False,
        window_days=7,
    )
    assert passed.value == Decimal("12.00")
    assert passed.meets_limit is False

    at_least = secondary_value(
        request(secondary_limit=82, secondary_operator=">="),
        numerator=50,
        denominator=60,
        pending=False,
        missing=False,
        window_days=7,
    )
    assert at_least.value == Decimal("83.33")
    assert at_least.meets_limit is True
