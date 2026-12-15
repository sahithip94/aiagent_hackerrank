"""Evidence selection for Stage 4A.

This module answers three questions and nothing else:

1. Which snapshot of a delivery may be used at the request's ``as_of`` cutoff?
2. Is that snapshot settled, pending, or missing?
3. Does a completed A/B comparison belong to this case, is it visible, and are
   its arms settled?

Reports are cumulative snapshots, not increments: two snapshots of the same
delivery are never added. The latest accepted snapshot wins; every other
visible snapshot stays in the audit trail with a disposition and a reason.

No objective formula lives here, and no ad-limit rule lives here.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date
from decimal import Decimal

from orchestrate.data.models import (
    AbTestRow,
    Ad,
    ComparisonGroup,
    Delivery,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
)

from orchestrate.metrics.models import (
    AFTER_CUTOFF,
    EXCLUDED_QUALITY,
    NOT_OWNED,
    PEER_CONTAMINATED,
    PENDING as PENDING_STATUS,
    SELECTED,
    SUPERSEDED,
    USABLE,
    ArmMetrics,
    ComparisonEvidence,
    OutcomeEvidence,
    SecondaryEvidence,
    SnapshotAudit,
    SnapshotRef,
    quantize_2dp,
)

#: Narrow quality screen agreed for Stage 4A. Only wording that states an
#: overlapping export (a rolling window with repeated counting) disqualifies an
#: otherwise settled row. Broader wording stays pending via ``count is None``
#: and is recorded in the audit.
_OVERLAPPING_EXPORT_MARKERS = (
    ("rolling", "14-day"),
    ("repeated household",),
)


def quality_exclusion(definition: str | None) -> str | None:
    """Return a rejection reason when a measurement definition is unusable.

    ``None`` means the definition does not disqualify the row. The rule is
    deliberately narrow: it matches only definitions that say the export is a
    rolling window *and* counts the same household more than once.
    """
    if not definition:
        return None
    text = definition.lower()
    for markers in _OVERLAPPING_EXPORT_MARKERS:
        if all(marker in text for marker in markers):
            return "overlapping export: " + definition.strip()
    return None


def _ordered(rows: Iterable[OutcomeReport | SecondaryReport]) -> list:
    return sorted(rows, key=lambda row: (row.reported_on, row.report_id))


def outcome_evidence(
    reports: Iterable[OutcomeReport],
    *,
    delivery_id: str,
    success_event: str,
    as_of: date,
) -> OutcomeEvidence:
    """Select the qualifying-outcome snapshot for one delivery.

    Rows for another event or another stage are ignored entirely: they are not
    evidence for this metric. Every row for the requested event and stage is
    audited, including rows published after the cutoff.
    """
    relevant = [
        row
        for row in reports
        if row.delivery_id == delivery_id
        and row.event == success_event
        and row.stage == "outcome"
    ]

    audit: list[SnapshotAudit] = []
    accepted: list[OutcomeReport] = []
    for row in _ordered(relevant):
        ref = SnapshotRef(
            report_id=row.report_id,
            reported_on=row.reported_on,
            settles_on=row.settles_on,
        )
        if row.reported_on > as_of:
            audit.append(
                SnapshotAudit(
                    ref=ref,
                    delivery_id=delivery_id,
                    count=row.count,
                    disposition=AFTER_CUTOFF,
                    reason="published after as_of",
                )
            )
            continue
        reason = quality_exclusion(row.measurement_definition)
        if reason is not None:
            audit.append(
                SnapshotAudit(
                    ref=ref,
                    delivery_id=delivery_id,
                    count=row.count,
                    disposition=EXCLUDED_QUALITY,
                    reason=reason,
                )
            )
            continue
        accepted.append(row)

    selected: OutcomeReport | None = accepted[-1] if accepted else None
    final_audit: list[SnapshotAudit] = list(audit)
    for row in accepted:
        ref = SnapshotRef(
            report_id=row.report_id,
            reported_on=row.reported_on,
            settles_on=row.settles_on,
        )
        is_selected = selected is not None and row.report_id == selected.report_id
        final_audit.append(
            SnapshotAudit(
                ref=ref,
                delivery_id=delivery_id,
                count=row.count,
                disposition=SELECTED if is_selected else SUPERSEDED,
            )
        )
    final_audit.sort(key=lambda entry: entry.ref.order)

    if selected is None:
        pending = False
        settled = 0
        usable = None
    elif selected.count is None:
        pending = True
        settled = 0
        usable = None
    else:
        pending = False
        settled = selected.count
        usable = selected.count

    return OutcomeEvidence(
        delivery_id=delivery_id,
        selected=next(
            (entry for entry in final_audit if entry.disposition == SELECTED), None
        ),
        settled_subtotal=settled,
        pending=pending,
        usable_total=usable,
        audit=tuple(final_audit),
    )


def secondary_evidence(
    reports: Iterable[SecondaryReport],
    *,
    delivery_id: str,
    metric: str,
    as_of: date,
) -> SecondaryEvidence:
    """Select the guardrail snapshot for one delivery.

    Only the exact requested metric name is considered. Deliveries often carry
    several different secondary metrics; matching by name is what keeps them
    apart.
    """
    relevant = [
        row
        for row in reports
        if row.delivery_id == delivery_id and row.metric == metric
    ]

    audit: list[SnapshotAudit] = []
    accepted: list[SecondaryReport] = []
    for row in _ordered(relevant):
        ref = SnapshotRef(
            report_id=row.report_id,
            reported_on=row.reported_on,
            settles_on=row.settles_on,
        )
        if row.reported_on > as_of:
            audit.append(
                SnapshotAudit(
                    ref=ref,
                    delivery_id=delivery_id,
                    numerator=row.numerator,
                    denominator=row.denominator,
                    window_days=row.window_days,
                    disposition=AFTER_CUTOFF,
                    reason="published after as_of",
                )
            )
            continue
        accepted.append(row)

    selected: SecondaryReport | None = accepted[-1] if accepted else None
    for row in accepted:
        ref = SnapshotRef(
            report_id=row.report_id,
            reported_on=row.reported_on,
            settles_on=row.settles_on,
        )
        is_selected = selected is not None and row.report_id == selected.report_id
        audit.append(
            SnapshotAudit(
                ref=ref,
                delivery_id=delivery_id,
                numerator=row.numerator,
                denominator=row.denominator,
                window_days=row.window_days,
                disposition=SELECTED if is_selected else SUPERSEDED,
            )
        )
    audit.sort(key=lambda entry: entry.ref.order)

    if selected is None:
        pending = False
        numerator = 0
        denominator = 0
    elif selected.numerator is None:
        pending = True
        numerator = 0
        denominator = 0
    else:
        pending = False
        numerator = selected.numerator
        denominator = selected.denominator

    return SecondaryEvidence(
        delivery_id=delivery_id,
        selected=next(
            (entry for entry in audit if entry.disposition == SELECTED), None
        ),
        settled_numerator=numerator,
        settled_denominator=denominator,
        pending=pending,
        audit=tuple(audit),
    )


def _pool_outcomes(evidence: Iterable[OutcomeEvidence]) -> tuple[int, bool, bool]:
    """Return ``(settled_subtotal, pending, missing)`` for a pooled pair."""
    items = tuple(evidence)
    return (
        sum(item.settled_subtotal for item in items),
        any(item.pending for item in items),
        any(item.selected is None for item in items),
    )


def _pool_secondary(
    evidence: Iterable[SecondaryEvidence],
) -> tuple[int, int, bool, bool]:
    """Return ``(numerator, denominator, pending, missing)`` for a pooled pair."""
    items = tuple(evidence)
    return (
        sum(item.settled_numerator for item in items),
        sum(item.settled_denominator for item in items),
        any(item.pending for item in items),
        any(item.selected is None for item in items),
    )


def comparison_evidence(
    group: ComparisonGroup,
    *,
    request: MarketingRequest,
    deliveries: Mapping[str, Delivery],
    client_delivery_ids: frozenset[str],
    client_ad_ids: frozenset[str],
    outcome_reports: Callable[[str], Iterable[OutcomeReport]],
    secondary_reports: Callable[[str], Iterable[SecondaryReport]],
) -> ComparisonEvidence:
    """Qualify one A/B comparison without selecting a winner.

    Ownership, cutoff, client-only membership and arm settlement are checked in
    that order. Arm values are pooled with the same snapshot rules as pairs.
    """
    rows: tuple[AbTestRow, ...] = tuple(
        row for arm in group.arms for row in arm.rows
    )
    delivery_ids = tuple(row.delivery_id for row in rows)
    reported_on = max((row.reported_on for row in rows), default=None)

    owned = all(delivery_id in client_delivery_ids for delivery_id in delivery_ids)
    at_cutoff = all(row.reported_on <= request.as_of for row in rows)
    client_only = all(
        delivery_id in deliveries
        and deliveries[delivery_id].ad_id in client_ad_ids
        for delivery_id in delivery_ids
    )

    arms: list[ArmMetrics] = []
    for arm in group.arms:
        arm_delivery_ids = tuple(row.delivery_id for row in arm.rows)
        spends = [
            deliveries[delivery_id].spend_usd
            for delivery_id in arm_delivery_ids
            if delivery_id in deliveries
        ]
        spend = sum(spends, Decimal("0"))
        outcomes = [
            outcome_evidence(
                outcome_reports(delivery_id),
                delivery_id=delivery_id,
                success_event=request.success_event,
                as_of=request.as_of,
            )
            for delivery_id in arm_delivery_ids
        ]
        count, pending, missing = _pool_outcomes(outcomes)
        total = None if pending or missing else count
        secondaries = [
            secondary_evidence(
                secondary_reports(delivery_id),
                delivery_id=delivery_id,
                metric=request.secondary_metric,
                as_of=request.as_of,
            )
            for delivery_id in arm_delivery_ids
        ]
        numerator, denominator, sec_pending, sec_missing = _pool_secondary(secondaries)
        if sec_pending or sec_missing or denominator == 0:
            secondary_value = None
        else:
            secondary_value = quantize_2dp(
                Decimal(numerator) * 100 / Decimal(denominator)
            )
        arms.append(
            ArmMetrics(
                arm_id=arm.arm_id,
                delivery_ids=arm_delivery_ids,
                spend_usd=spend,
                qualifying_outcomes=total,
                cost_per_outcome=(
                    quantize_2dp(spend / Decimal(total))
                    if total is not None and total > 0
                    else None
                ),
                secondary_numerator=numerator,
                secondary_denominator=denominator,
                secondary_value=secondary_value,
                pending=pending or sec_pending,
            )
        )

    if not owned:
        status, reason = NOT_OWNED, "comparison spans deliveries outside this case"
    elif not at_cutoff:
        status, reason = AFTER_CUTOFF, "comparison reported after as_of"
    elif not client_only:
        status, reason = PEER_CONTAMINATED, "comparison contains peer deliveries"
    elif any(arm.pending for arm in arms):
        status, reason = PENDING_STATUS, "at least one arm is still settling"
    else:
        status, reason = USABLE, None

    return ComparisonEvidence(
        comparison_id=group.comparison_id,
        status=status,
        reason=reason,
        reported_on=reported_on,
        arms=tuple(arms),
    )


def client_ad_ids(ads: Iterable[Ad]) -> frozenset[str]:
    """IDs of the campaign's own ads."""
    return frozenset(ad.ad_id for ad in ads if ad.ad_source == "campaign")
