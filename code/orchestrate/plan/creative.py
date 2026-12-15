"""Deterministic creative recommendations, emitted only when the request asks.

No image or video is interpreted here. The builders use what the records
contain: the ad copy text, the video segment engagement counts and the
delivery context. When the request does not explicitly ask for a creative or
test idea, the result is ``()``; when there is no inspectable creative, it is
also ``()`` rather than an invented recommendation.
"""

from __future__ import annotations

import re
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from orchestrate.data.bundle import CaseBundle
from orchestrate.metrics.models import CaseMetrics, PairMetrics

from orchestrate.allocation.models import AllocationPlan
from orchestrate.plan.models import CreativeRecommendation

_CREATIVE_ASK = re.compile(
    r"(propose|recommend|draft|sketch|write|specify)[^.]{0,120}"
    r"(test|edit|sentence|opening|shot|copy|creative|still|scene|follow-up)",
    re.I,
)


def asks_for_creative(question: str) -> bool:
    """Return whether the request explicitly asks for a creative/test idea."""
    return bool(_CREATIVE_ASK.search(question))


def _clock(seconds: Decimal) -> str:
    """Format an exact seconds value as ``MM:SS[.fff]``, trimming zeros."""
    minutes = int(seconds // 60)
    rest = seconds - minutes * 60
    if rest == rest.to_integral_value():
        return f"{minutes:02d}:{int(rest):02d}"
    integer, _, fraction = format(rest.normalize(), "f").partition(".")
    return f"{minutes:02d}:{int(integer):02d}.{fraction}"


def format_timestamp(milliseconds: int) -> str:
    """Format an exact millisecond value as ``MM:SS[.fff]``."""
    return _clock(Decimal(milliseconds) / Decimal(1000))


def format_interval(start_ms: int, end_ms: int) -> str:
    """Format a segment interval so the display is always inside it.

    The displayed start is rounded up and the displayed end down, so
    ``shown_start >= start`` and ``shown_end <= end``. If one-decimal rounding
    collapses the interval (both ends display the same value), precision is
    increased up to milliseconds. Millisecond inputs are exact, so the final
    attempt cannot fall outside the true interval.

    Example: a segment 34.61s-35.8s displays as ``00:34.7-00:35.8``, never
    ``00:34.6``, which would point before the segment.
    """
    start = Decimal(start_ms) / Decimal(1000)
    end = Decimal(end_ms) / Decimal(1000)
    for places in (1, 2, 3):
        quantum = Decimal(1).scaleb(-places)
        shown_start = start.quantize(quantum, rounding=ROUND_CEILING)
        shown_end = end.quantize(quantum, rounding=ROUND_FLOOR)
        collapsed = shown_start >= shown_end
        if not collapsed or places == 3:
            return f"{_clock(shown_start)}\u2013{_clock(shown_end)}"
    raise AssertionError("unreachable: millisecond precision is exact")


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
    for pair in ordered:
        if pair.primary.status == "confirmed" and pair.secondary.meets_limit is True:
            return pair
    return ordered[0] if ordered else None


def creative_recommendations(
    bundle: CaseBundle,
    metrics: CaseMetrics,
    plan: AllocationPlan,
) -> tuple[CreativeRecommendation, ...]:
    """One grounded creative idea, or ``()`` when none is justified."""
    if not asks_for_creative(bundle.request.question):
        return ()
    pair = _focus_pair(metrics, plan)
    if pair is None:
        return ()
    ad = next(
        (candidate for candidate in bundle.client_ads if candidate.ad_id == pair.pair.ad_id),
        None,
    )
    if ad is None:
        return ()

    delivery_ids = {
        delivery.delivery_id
        for delivery in bundle.client_deliveries
        if delivery.ad_id == ad.ad_id and delivery.scope_id == pair.pair.scope_id
    }
    segments = [
        segment
        for segment in bundle.video_segments
        if segment.delivery_id in delivery_ids
        and segment.reported_on <= bundle.request.as_of
    ]
    if segments:
        def rate(segment) -> Decimal:
            if not segment.playbacks_at_start:
                return Decimal("0")
            return Decimal(segment.cta_clicks or 0) * 100 / Decimal(
                segment.playbacks_at_start
            )

        best = max(
            segments,
            key=lambda segment: (rate(segment), segment.playbacks_at_start, segment.segment_report_id),
        )
        if (best.cta_clicks or 0) > 0:
            reference = format_interval(
                best.segment_start_ms, best.segment_end_ms
            )
            return (
                CreativeRecommendation(
                    ad_variant_id=ad.ad_id,
                    element="video opening",
                    proposed_change=(
                        f"Open with the segment at {reference}; it drew "
                        f"{best.cta_clicks} CTA clicks from "
                        f"{best.playbacks_at_start} playbacks."
                    ),
                    reference=reference,
                    reason=(
                        "Highest CTA clicks per 100 playbacks among the "
                        "visible segments."
                    ),
                    source_id=best.segment_report_id,
                ),
            )

    if ad.ad_copy:
        sentences = [
            sentence
            for sentence in re.split(r"(?<=[.!?])\s+", ad.ad_copy.strip())
            if sentence
        ]
        if sentences:
            second = sentences[1] if len(sentences) > 1 else sentences[0]
            element = (
                "second sentence of the copy"
                if len(sentences) > 1
                else "primary copy"
            )
            return (
                CreativeRecommendation(
                    ad_variant_id=ad.ad_id,
                    element=element,
                    proposed_change=(
                        "Replace it with the verified next step and the "
                        "expected result."
                    ),
                    reference=second,
                    reason=(
                        "The copy is the only inspectable creative element "
                        "for this delivery."
                    ),
                    source_id=ad.ad_id,
                ),
            )
    return ()
