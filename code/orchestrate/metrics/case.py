"""Assemble one :class:`CaseMetrics` from one :class:`CaseBundle`.

This is the only public entry point of the metric layer. It builds the
candidate universe, pools deliveries per ``(ad, scope)`` pair, calls the
evidence and objective modules, and qualifies A/B comparisons. It ranks
nothing and allocates nothing.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Literal

from orchestrate.data.bundle import CaseBundle
from orchestrate.data.models import (
    AdLimit,
    Delivery,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
)
from orchestrate.data.store import DatasetStore

from orchestrate.metrics.evidence import (
    comparison_evidence,
    outcome_evidence,
    secondary_evidence,
)
from orchestrate.metrics.models import (
    CaseMetrics,
    ComparisonEvidence,
    OutcomeEvidence,
    PairKey,
    PairMetrics,
    SecondaryEvidence,
)
from orchestrate.metrics.objectives import (
    FAMILY_MAX_OPTION_PLAN,
    FAMILY_NET_PER_UNIT,
    FAMILY_NET_PROJECTION,
    FAMILY_MAX_PROJECTION,
    FAMILY_UNCLASSIFIED,
    family,
    limit_selection,
    primary_value,
    secondary_value,
)
from orchestrate.metrics.question import QuestionFacts, parse_question


def _by_delivery(rows) -> dict[str, tuple]:
    grouped: dict[str, list] = defaultdict(list)
    for row in rows:
        grouped[row.delivery_id].append(row)
    return {delivery_id: tuple(items) for delivery_id, items in grouped.items()}


def _dedupe(values) -> tuple:
    seen: set = set()
    ordered: list = []
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return tuple(ordered)


def _pool_outcomes(items: tuple[OutcomeEvidence, ...]) -> tuple[int, bool, bool]:
    return (
        sum(item.settled_subtotal for item in items),
        any(item.pending for item in items),
        any(item.selected is None for item in items),
    )


def _pool_secondary(
    items: tuple[SecondaryEvidence, ...],
) -> tuple[int, int, bool, bool]:
    return (
        sum(item.settled_numerator for item in items),
        sum(item.settled_denominator for item in items),
        any(item.pending for item in items),
        any(item.selected is None for item in items),
    )


def _pair_metrics(
    *,
    request: MarketingRequest,
    facts: QuestionFacts,
    ad_id: str,
    scope_id: str,
    deliveries: tuple[Delivery, ...],
    outcomes: dict[str, tuple[OutcomeReport, ...]],
    secondaries: dict[str, tuple[SecondaryReport, ...]],
    limits: dict[tuple[str, str], tuple[AdLimit, ...]],
    scope_cap: Decimal | None,
) -> PairMetrics:
    spend = sum((delivery.spend_usd for delivery in deliveries), Decimal("0"))

    outcome_items = tuple(
        outcome_evidence(
            outcomes.get(delivery.delivery_id, ()),
            delivery_id=delivery.delivery_id,
            success_event=request.success_event,
            as_of=request.as_of,
        )
        for delivery in deliveries
    )
    settled_outcomes, pending, missing = _pool_outcomes(outcome_items)
    total = None if pending or missing else settled_outcomes

    secondary_items = tuple(
        secondary_evidence(
            secondaries.get(delivery.delivery_id, ()),
            delivery_id=delivery.delivery_id,
            metric=request.secondary_metric,
            as_of=request.as_of,
        )
        for delivery in deliveries
    )
    numerator, denominator, sec_pending, sec_missing = _pool_secondary(
        secondary_items
    )

    windows = {
        item.selected.window_days
        for item in secondary_items
        if item.selected is not None and item.selected.window_days is not None
    }
    window_days = windows.pop() if len(windows) == 1 else None

    notes: list[str] = []
    fam = family(request, facts)
    limit = None
    if fam in (FAMILY_MAX_PROJECTION, FAMILY_NET_PROJECTION):
        limit = limit_selection(
            limits.get((scope_id, ad_id), ()),
            request=request,
            ad_id=ad_id,
            scope_id=scope_id,
        )

    if pending:
        if settled_outcomes:
            notes.append(
                f"aggregate pending; settled outcome subtotal {settled_outcomes} retained"
            )
        else:
            notes.append("aggregate pending; no settled outcome subtotal")
    if missing:
        notes.append("no visible qualifying-outcome report for at least one delivery")
    if sec_pending:
        if numerator or denominator:
            notes.append(
                "guardrail pending; settled subtotal "
                f"{numerator}/{denominator} retained"
            )
        else:
            notes.append("guardrail pending; no settled subtotal")
    if sec_missing:
        notes.append("no visible guardrail report for at least one delivery")
    if len(windows) > 1:
        notes.append(f"guardrail window_days differ across reports: {sorted(windows)}")
    if fam == FAMILY_MAX_OPTION_PLAN:
        notes.append(
            "fixed option plan: overlapping booking options are not pair-shaped; "
            "option choice is deferred to allocation"
        )
    if fam == FAMILY_UNCLASSIFIED:
        notes.append(
            "objective family unclassified; no verified question grammar matched"
        )
    if fam == FAMILY_NET_PER_UNIT and facts.unit_terms_error:
        notes.append(f"per-unit terms unparsed: {facts.unit_terms_error}")
    if (
        fam == FAMILY_NET_PER_UNIT
        and facts.unit_terms is not None
        and facts.unit_terms.for_ad(ad_id) is None
    ):
        notes.append(f"per-unit contribution missing for {ad_id}")
    if limit is not None:
        if limit.status != "resolved":
            notes.append(f"ad-limit selection {limit.status}")
        elif limit.reservation_usd is not None:
            if scope_cap is not None and scope_cap < limit.reservation_usd:
                notes.append(
                    "diagnostic: scope cap "
                    f"{scope_cap} is below reservation {limit.reservation_usd}"
                )
            if request.budget_usd < limit.reservation_usd:
                notes.append(
                    "diagnostic: campaign budget "
                    f"{request.budget_usd} is below reservation {limit.reservation_usd}"
                )

    primary = primary_value(
        request,
        ad_id=ad_id,
        facts=facts,
        spend_usd=spend,
        settled_subtotal=settled_outcomes,
        pending=pending,
        missing=missing,
        limit=limit,
    )
    secondary = secondary_value(
        request,
        numerator=numerator,
        denominator=denominator,
        pending=sec_pending,
        missing=sec_missing,
        window_days=window_days,
    )

    evidence_ids = _dedupe(
        [
            *(delivery.delivery_id for delivery in deliveries),
            *(
                item.selected.ref.report_id
                for item in outcome_items
                if item.selected is not None
            ),
            *(
                item.selected.ref.report_id
                for item in secondary_items
                if item.selected is not None
            ),
            *([limit.chosen.limit_id] if limit and limit.chosen else []),
        ]
    )

    return PairMetrics(
        pair=PairKey(ad_id=ad_id, scope_id=scope_id),
        spend_usd=spend,
        qualifying_outcomes=total,
        primary=primary,
        secondary=secondary,
        evidence_ids=evidence_ids,
        outcome_evidence=outcome_items,
        secondary_evidence=secondary_items,
        settled_outcome_subtotal=settled_outcomes,
        settled_secondary_numerator=numerator,
        settled_secondary_denominator=denominator,
        ad_limit=limit,
        notes=tuple(notes),
    )


def build_case_metrics(bundle: CaseBundle) -> CaseMetrics:
    """Build the Stage 4A evidence for one request."""
    request = bundle.request
    facts = parse_question(request.question)

    scopes = {scope.scope_id: scope for scope in bundle.scopes if scope.eligible}
    client_ads = {
        ad.ad_id for ad in bundle.client_ads if ad.ad_source == "campaign"
    }

    grouped: dict[tuple[str, str], list[Delivery]] = defaultdict(list)
    for delivery in bundle.client_deliveries:
        if delivery.delivery_date > request.as_of:
            continue
        if delivery.scope_id not in scopes:
            continue
        if delivery.ad_id not in client_ads:
            continue
        grouped[(delivery.ad_id, delivery.scope_id)].append(delivery)

    outcomes = _by_delivery(bundle.outcome_reports)
    secondaries = _by_delivery(bundle.secondary_reports)
    limit_rows: dict[tuple[str, str], list[AdLimit]] = defaultdict(list)
    for row in bundle.ad_limits:
        limit_rows[(row.scope_id, row.ad_id)].append(row)
    limits = {key: tuple(value) for key, value in limit_rows.items()}

    pairs = tuple(
        _pair_metrics(
            request=request,
            facts=facts,
            ad_id=ad_id,
            scope_id=scope_id,
            deliveries=tuple(
                sorted(deliveries, key=lambda d: (d.delivery_date, d.delivery_id))
            ),
            outcomes=outcomes,
            secondaries=secondaries,
            limits=limits,
            scope_cap=scopes[scope_id].max_spend_usd,
        )
        for (ad_id, scope_id), deliveries in sorted(
            grouped.items(), key=lambda item: (item[0][1], item[0][0])
        )
    )

    deliveries_by_id = {
        delivery.delivery_id: delivery
        for delivery in (*bundle.client_deliveries, *bundle.peer_deliveries)
    }
    comparisons: tuple[ComparisonEvidence, ...] = tuple(
        comparison_evidence(
            group,
            request=request,
            deliveries=deliveries_by_id,
            client_delivery_ids=frozenset(
                delivery.delivery_id for delivery in bundle.client_deliveries
            ),
            client_ad_ids=frozenset(client_ads),
            outcome_reports=lambda delivery_id: outcomes.get(delivery_id, ()),
            secondary_reports=lambda delivery_id: secondaries.get(delivery_id, ()),
        )
        for group in bundle.comparisons
    )

    case_notes: list[str] = []
    if not pairs:
        case_notes.append("no candidate pairs")
    if facts.option_plan:
        case_notes.append(
            "question offers fixed booking options rather than independent pairs"
        )
    if facts.audit_deferral:
        case_notes.append(
            "question instructs deferral when the latest audit is pending; "
            "allocation must apply it"
        )
    if (
        facts.at_least_pct is not None
        and facts.at_least_pct != request.secondary_limit_pct
    ):
        case_notes.append(
            "diagnostic: question states 'at least "
            f"{facts.at_least_pct}%' but request limit is "
            f"{request.secondary_limit_pct}%"
        )

    audit = tuple(
        entry
        for pair in pairs
        for entry in (
            *(
                snapshot
                for item in pair.outcome_evidence
                for snapshot in item.audit
            ),
            *(
                snapshot
                for item in pair.secondary_evidence
                for snapshot in item.audit
            ),
            *((row for row in pair.ad_limit.rows) if pair.ad_limit else ()),
        )
    )

    return CaseMetrics(
        case_id=request.case_id,
        campaign_id=request.campaign_id,
        as_of=request.as_of,
        objective=request.objective,
        secondary_metric=request.secondary_metric,
        pairs=pairs,
        comparisons=comparisons,
        audit=audit,
        notes=tuple(case_notes),
    )


def build_dataset_metrics(
    store: DatasetStore,
    *,
    source: Literal["scored", "sample"] = "scored",
) -> tuple[CaseMetrics, ...]:
    """Build metrics for every request of one source, in request-file order."""
    case_ids = store.case_ids() if source == "scored" else store.sample_case_ids()
    return tuple(
        build_case_metrics(store.bundle(case_id, source=source))
        for case_id in case_ids
    )
