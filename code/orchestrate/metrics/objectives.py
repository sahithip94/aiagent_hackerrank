"""Objective formulas, ad-limit selection and guardrail comparison.

The request's ``objective`` field is authoritative. This module dispatches on
it and on the request's own fields (``outcome_value_usd`` and
``incentive_cost_usd`` are set only on ``net_value`` requests), using the
question grammar only where no field carries the information.

Every money value is a :class:`decimal.Decimal`. Counting values stay integers
until they are wrapped for output. Percentages are compared at full precision
and rounded only for presentation.
"""

from __future__ import annotations

import re
from decimal import ROUND_FLOOR, Decimal

from orchestrate.data.models import AdLimit, MarketingRequest

from orchestrate.metrics.models import (
    AFTER_CUTOFF,
    AMBIGUOUS,
    CANDIDATE,
    CONFIRMED,
    NOT_APPROVED,
    PENDING,
    PROJECTED,
    SUPERSEDED,
    UNAVAILABLE,
    AdLimitAudit,
    AdLimitSelection,
    MetricValue,
    SecondaryValue,
    quantize_2dp,
)
from orchestrate.metrics.question import QuestionFacts

# Objective families.
FAMILY_COST = "cost_per_outcome"
FAMILY_MAX = "max_confirmed_outcomes"
FAMILY_MAX_PROJECTION = "max_confirmed_outcomes_projection"
FAMILY_MAX_OPTION_PLAN = "max_confirmed_outcomes_option_plan"
FAMILY_NET = "net_value"
FAMILY_NET_PROJECTION = "net_value_projection"
FAMILY_NET_PER_UNIT = "net_value_per_unit"
FAMILY_UNCLASSIFIED = "unclassified"

# Fixed reason vocabulary. Classification is recorded, never silent; a row
# with no recognised phrase stays unlabelled and cannot become the chosen row.
_VOCABULARY = (
    ("signed_indivisible", re.compile(r"Signed indivisible booking", re.I)),
    ("signed_finance", re.compile(r"Signed account finance terms", re.I)),
    ("contribution", re.compile(r"Contribution is \$[0-9.]+ per qualifying order", re.I)),
    ("provisional", re.compile(r"provisional", re.I)),
    ("supersedes", re.compile(r"supersedes", re.I)),
    ("superseded_by", re.compile(r"superseded by", re.I)),
    ("not_approved", re.compile(r"Not approved for the current booking", re.I)),
    ("next_cycle", re.compile(r"Next-cycle finance revision", re.I)),
    ("next_proposal", re.compile(r"Next booking proposal", re.I)),
    ("placement_clearance", re.compile(r"placement clearance", re.I)),
)
_SIGNED = frozenset({"signed_indivisible", "signed_finance"})
_DISQUALIFYING = frozenset(
    {"supersedes", "superseded_by", "not_approved", "next_cycle"}
)
_CONTRIBUTION = re.compile(
    r"Contribution is \$([0-9][0-9,]*(?:\.[0-9]+)?) per qualifying order", re.I
)


def family(request: MarketingRequest, facts: QuestionFacts) -> str:
    """Return the formula family for one request."""
    if request.objective == "cost_per_outcome":
        return FAMILY_COST
    if request.objective == "max_confirmed_outcomes":
        if facts.option_plan:
            return FAMILY_MAX_OPTION_PLAN
        if facts.projects_round_down:
            return FAMILY_MAX_PROJECTION
        return FAMILY_MAX
    if request.objective == "net_value":
        if request.outcome_value_usd is not None:
            return FAMILY_NET
        if request.incentive_cost_usd is not None:
            return FAMILY_NET_PROJECTION
        if facts.unit_terms is not None:
            return FAMILY_NET_PER_UNIT
        return FAMILY_UNCLASSIFIED
    return FAMILY_UNCLASSIFIED


def _floor(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


def _labels(reason: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    labels: list[str] = []
    matched: list[str] = []
    for name, pattern in _VOCABULARY:
        match = pattern.search(reason)
        if match:
            labels.append(name)
            matched.append(match.group(0))
    return tuple(labels), tuple(matched)


def limit_selection(
    rows: tuple[AdLimit, ...],
    *,
    request: MarketingRequest,
    ad_id: str,
    scope_id: str,
) -> AdLimitSelection:
    """Classify an ad-limit history and select at most one row.

    The approved rule requires two independent signals to agree: the latest
    visible row must also be the unique signed, non-superseded,
    non-disapproved row. Anything else is ``ambiguous`` rather than a guess.
    """
    audits: list[AdLimitAudit] = []
    for row in rows:
        labels, matched = _labels(row.reason or "")
        visible = row.effective_on <= request.as_of and row.reported_on <= request.as_of
        if not visible:
            disposition = AFTER_CUTOFF
        elif "not_approved" in labels or "next_cycle" in labels:
            disposition = NOT_APPROVED
        elif "supersedes" in labels or "superseded_by" in labels:
            disposition = SUPERSEDED
        elif _SIGNED & set(labels):
            disposition = CANDIDATE
        else:
            disposition = AMBIGUOUS
        audits.append(
            AdLimitAudit(
                limit_id=row.limit_id,
                max_spend_usd=row.max_spend_usd,
                remaining_capacity=row.remaining_capacity,
                effective_on=row.effective_on,
                reported_on=row.reported_on,
                visible=visible,
                labels=labels,
                matched_text=matched,
                disposition=disposition,
            )
        )

    visible_rows = [audit for audit in audits if audit.visible]
    if not visible_rows:
        return AdLimitSelection(
            ad_id=ad_id,
            scope_id=scope_id,
            chosen=None,
            status="none_visible",
            rows=tuple(audits),
            reservation_usd=None,
            contribution_usd=None,
            resolved_by=None,
        )

    latest = max(
        visible_rows,
        key=lambda audit: (audit.effective_on, audit.reported_on, audit.limit_id),
    )
    signed_clean = [
        audit
        for audit in visible_rows
        if _SIGNED & set(audit.labels) and not (_DISQUALIFYING & set(audit.labels))
    ]
    if len(signed_clean) == 1 and signed_clean[0].limit_id == latest.limit_id:
        chosen = signed_clean[0]
        status = "resolved"
        resolved_by = "latest visible row is the unique signed, non-superseded row"
    else:
        chosen = None
        status = "ambiguous"
        resolved_by = None

    contribution = None
    if chosen is not None:
        match = _CONTRIBUTION.search(
            next(row.reason for row in rows if row.limit_id == chosen.limit_id)
        )
        if match:
            contribution = Decimal(match.group(1).replace(",", ""))

    return AdLimitSelection(
        ad_id=ad_id,
        scope_id=scope_id,
        chosen=chosen,
        status=status,
        rows=tuple(audits),
        reservation_usd=chosen.max_spend_usd if chosen else None,
        contribution_usd=contribution,
        resolved_by=resolved_by,
    )


def primary_value(
    request: MarketingRequest,
    *,
    ad_id: str,
    facts: QuestionFacts,
    spend_usd: Decimal,
    settled_subtotal: int,
    pending: bool,
    missing: bool,
    limit: AdLimitSelection | None,
) -> MetricValue:
    """Compute the primary metric for one pooled pair."""
    fam = family(request, facts)

    if fam == FAMILY_COST:
        if pending:
            return MetricValue("cost_per_outcome", None, "USD", PENDING)
        if missing:
            return MetricValue("cost_per_outcome", None, "USD", UNAVAILABLE)
        if settled_subtotal == 0:
            # Approved D1: undefined cost is unavailable, never zero.
            return MetricValue("cost_per_outcome", None, "USD", UNAVAILABLE)
        return MetricValue(
            "cost_per_outcome",
            quantize_2dp(spend_usd / Decimal(settled_subtotal)),
            "USD",
            CONFIRMED,
        )

    if fam in (FAMILY_MAX, FAMILY_MAX_OPTION_PLAN):
        if pending:
            return MetricValue("max_confirmed_outcomes", None, "count", PENDING)
        if missing:
            return MetricValue("max_confirmed_outcomes", None, "count", UNAVAILABLE)
        return MetricValue(
            "max_confirmed_outcomes", Decimal(settled_subtotal), "count", CONFIRMED
        )

    if fam == FAMILY_MAX_PROJECTION:
        if pending:
            return MetricValue("max_confirmed_outcomes", None, "count", PENDING)
        if missing:
            return MetricValue("max_confirmed_outcomes", None, "count", UNAVAILABLE)
        if limit is None or limit.status != "resolved" or limit.reservation_usd is None:
            return MetricValue("max_confirmed_outcomes", None, "count", UNAVAILABLE)
        if spend_usd == 0:
            return MetricValue("max_confirmed_outcomes", None, "count", UNAVAILABLE)
        projected = _floor(
            limit.reservation_usd * Decimal(settled_subtotal) / spend_usd
        )
        return MetricValue(
            "max_confirmed_outcomes", Decimal(projected), "count", PROJECTED
        )

    if fam == FAMILY_NET:
        if pending:
            return MetricValue("net_value", None, "USD", PENDING)
        if missing:
            return MetricValue("net_value", None, "USD", UNAVAILABLE)
        value = (
            Decimal(settled_subtotal) * request.outcome_value_usd - spend_usd
        )
        return MetricValue("net_value", quantize_2dp(value), "USD", CONFIRMED)

    if fam == FAMILY_NET_PER_UNIT:
        if facts.unit_terms is None:
            return MetricValue("net_value", None, "USD", UNAVAILABLE)
        if pending:
            return MetricValue("net_value", None, "USD", PENDING)
        if missing:
            return MetricValue("net_value", None, "USD", UNAVAILABLE)
        amount = facts.unit_terms.for_ad(ad_id)
        if amount is None:
            return MetricValue("net_value", None, "USD", UNAVAILABLE)
        return MetricValue(
            "net_value",
            quantize_2dp(amount * Decimal(settled_subtotal)),
            "USD",
            CONFIRMED,
        )

    if fam == FAMILY_NET_PROJECTION:
        if pending:
            return MetricValue("net_value", None, "USD", PENDING)
        if missing:
            return MetricValue("net_value", None, "USD", UNAVAILABLE)
        if (
            limit is None
            or limit.status != "resolved"
            or limit.reservation_usd is None
            or limit.contribution_usd is None
            or request.incentive_cost_usd is None
            or spend_usd == 0
        ):
            return MetricValue("net_value", None, "USD", UNAVAILABLE)
        projected = _floor(
            limit.reservation_usd * Decimal(settled_subtotal) / spend_usd
        )
        value = (
            Decimal(projected)
            * (limit.contribution_usd - request.incentive_cost_usd)
            - limit.reservation_usd
        )
        return MetricValue("net_value", quantize_2dp(value), "USD", PROJECTED)

    return MetricValue(request.objective, None, "USD", UNAVAILABLE)


def secondary_value(
    request: MarketingRequest,
    *,
    numerator: int,
    denominator: int,
    pending: bool,
    missing: bool,
    window_days: int | None,
) -> SecondaryValue:
    """Compute and check the guardrail.

    ``meets_limit`` is decided on the full-precision rate. ``value`` is the
    rounded presentation only.
    """
    operator = request.secondary_operator
    limit = request.secondary_limit_pct

    if missing:
        return SecondaryValue(
            name=request.secondary_metric,
            value=None,
            raw_value=None,
            unit="percent",
            status=UNAVAILABLE,
            operator=operator,
            limit=limit,
            meets_limit=None,
            numerator=numerator,
            denominator=denominator,
            window_days=window_days,
        )
    if pending:
        return SecondaryValue(
            name=request.secondary_metric,
            value=None,
            raw_value=None,
            unit="percent",
            status=PENDING,
            operator=operator,
            limit=limit,
            meets_limit=None,
            numerator=numerator,
            denominator=denominator,
            window_days=window_days,
        )
    if denominator == 0:
        return SecondaryValue(
            name=request.secondary_metric,
            value=None,
            raw_value=None,
            unit="percent",
            status=UNAVAILABLE,
            operator=operator,
            limit=limit,
            meets_limit=None,
            numerator=numerator,
            denominator=denominator,
            window_days=window_days,
        )

    raw = Decimal(numerator) * 100 / Decimal(denominator)
    meets = raw <= limit if operator == "<=" else raw >= limit
    return SecondaryValue(
        name=request.secondary_metric,
        value=quantize_2dp(raw),
        raw_value=raw,
        unit="percent",
        status=CONFIRMED,
        operator=operator,
        limit=limit,
        meets_limit=meets,
        numerator=numerator,
        denominator=denominator,
        window_days=window_days,
    )
