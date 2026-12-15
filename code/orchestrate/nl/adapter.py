"""Experimental adapter: validated interpretation -> temporary CaseBundle.

The adapter never touches ``DatasetStore``. It builds a new ``CaseBundle`` with
``dataclasses.replace`` and only changes what the user explicitly requested:

* the request budget,
* the client scopes and their client-side evidence (deliveries, reports, video
  segments, comparisons, ad limits),
* an explicitly supplied secondary limit.

Peer scopes and peer evidence are benchmark context and are left untouched;
they never enter a client allocation. Eligibility, ad-level caps and scope caps
are copied unchanged for every kept scope.

A conflict with the reference case (objective, success event, guardrail metric
or operator) is an :class:`AdapterError`, never a silent inheritance. Missing
optional values are inherited with an explicit note. When the restrictions
leave no scope, a clarification is returned instead of an empty plan.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from orchestrate.data.bundle import CaseBundle

from orchestrate.nl.validator import NormalizedRequest


class AdapterError(ValueError):
    """The interpretation contradicts the reference case or is unusable."""


@dataclass(frozen=True, slots=True)
class AdaptedCase:
    """A temporary bundle plus what the adapter changed."""

    bundle: CaseBundle
    notes: tuple[str, ...]
    removed_scope_ids: tuple[str, ...]
    removed_delivery_ids: tuple[str, ...]
    removed_comparison_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AdaptationClarification:
    """More information is needed before a bundle can be built."""

    code: str
    question: str


def adapt_case(
    bundle: CaseBundle, interpretation: NormalizedRequest
) -> AdaptedCase | AdaptationClarification:
    """Apply a validated interpretation to a copy of ``bundle``."""
    if interpretation is None:
        raise AdapterError("validation produced no normalized request")

    request = bundle.request
    notes: list[str] = []

    if interpretation.objective is not None:
        if interpretation.objective != request.objective:
            raise AdapterError(
                f"objective {interpretation.objective!r} conflicts with the "
                f"reference case's {request.objective!r}"
            )
    else:
        notes.append(
            f"objective not supplied; reference case {request.objective!r} applies"
        )

    if interpretation.success_event is not None:
        if interpretation.success_event != request.success_event:
            raise AdapterError(
                f"success event {interpretation.success_event!r} conflicts with "
                f"the reference case's {request.success_event!r}"
            )
    else:
        notes.append(
            "success event not supplied; reference case "
            f"{request.success_event!r} applies"
        )

    limit_override = request.secondary_limit_pct
    if interpretation.secondary_constraint is not None:
        metric, operator, limit = interpretation.secondary_constraint
        if metric != request.secondary_metric:
            raise AdapterError(
                f"guardrail {metric!r} conflicts with the reference case's "
                f"{request.secondary_metric!r}"
            )
        if operator != request.secondary_operator:
            raise AdapterError(
                f"guardrail operator {operator!r} conflicts with the reference "
                f"case's {request.secondary_operator!r}"
            )
        if limit != Decimal(request.secondary_limit_pct):
            if limit != limit.to_integral_value() or not (0 <= limit <= 100):
                return AdaptationClarification(
                    "secondary_limit",
                    "The guardrail limit must be a whole percentage between 0 "
                    "and 100. Which limit should be used?",
                )
            limit_override = int(limit)
            notes.append(
                f"explicit guardrail limit {limit} overrides the case's "
                f"{request.secondary_limit_pct}"
            )
    else:
        notes.append(
            "guardrail not supplied; reference case "
            f"{request.secondary_metric!r} {request.secondary_operator} "
            f"{request.secondary_limit_pct} applies"
        )

    budget = (
        interpretation.budget_usd
        if interpretation.budget_usd is not None
        else request.budget_usd
    )
    if interpretation.budget_usd is None:
        notes.append(
            f"budget not supplied; reference case budget {request.budget_usd} applies"
        )

    all_scope_ids = {scope.scope_id for scope in bundle.scopes}
    include = (
        set(interpretation.include_scope_ids)
        if interpretation.include_scope_ids
        else all_scope_ids
    )
    kept = (include - set(interpretation.exclude_scope_ids)) & all_scope_ids
    if not kept:
        return AdaptationClarification(
            "no_scope",
            "The location restrictions leave no scope of this case. "
            "Which market should be used?",
        )

    scopes = tuple(scope for scope in bundle.scopes if scope.scope_id in kept)
    client_deliveries = tuple(
        delivery
        for delivery in bundle.client_deliveries
        if delivery.scope_id in kept
    )
    kept_delivery_ids = {delivery.delivery_id for delivery in client_deliveries}
    removed_delivery_ids = tuple(
        sorted(
            {delivery.delivery_id for delivery in bundle.client_deliveries}
            - kept_delivery_ids
        )
    )
    peer_delivery_ids = {
        delivery.delivery_id for delivery in bundle.peer_deliveries
    }
    peer_scope_ids = {scope.scope_id for scope in bundle.peer_scopes}

    def keep_delivery(delivery_id: str) -> bool:
        return delivery_id in kept_delivery_ids or delivery_id in peer_delivery_ids

    outcome_reports = tuple(
        report for report in bundle.outcome_reports if keep_delivery(report.delivery_id)
    )
    secondary_reports = tuple(
        report
        for report in bundle.secondary_reports
        if keep_delivery(report.delivery_id)
    )
    video_segments = tuple(
        segment
        for segment in bundle.video_segments
        if keep_delivery(segment.delivery_id)
    )
    comparisons = tuple(
        group
        for group in bundle.comparisons
        if all(
            keep_delivery(row.delivery_id)
            for arm in group.arms
            for row in arm.rows
        )
    )
    kept_comparison_ids = {group.comparison_id for group in comparisons}
    removed_comparison_ids = tuple(
        sorted(
            group.comparison_id
            for group in bundle.comparisons
            if group.comparison_id not in kept_comparison_ids
        )
    )
    ad_limits = tuple(
        row
        for row in bundle.ad_limits
        if row.scope_id in kept or row.scope_id in peer_scope_ids
    )

    removed_scope_ids = tuple(sorted(all_scope_ids - kept))
    if removed_scope_ids:
        notes.append(f"removed scopes: {', '.join(removed_scope_ids)}")
    if removed_delivery_ids:
        notes.append(
            f"removed client deliveries: {', '.join(removed_delivery_ids)}"
        )
    if removed_comparison_ids:
        notes.append(
            f"removed comparisons spanning removed deliveries: "
            f"{', '.join(removed_comparison_ids)}"
        )
    if interpretation.creative_requested:
        notes.append("creative requested; the pipeline still decides from the question")
    if interpretation.comparison_requested:
        notes.append("comparison requested; the pipeline still decides from the question")

    adapted_request = replace(
        request,
        budget_usd=budget,
        secondary_limit_pct=limit_override,
    )
    return AdaptedCase(
        bundle=replace(
            bundle,
            request=adapted_request,
            scopes=scopes,
            client_deliveries=client_deliveries,
            outcome_reports=outcome_reports,
            secondary_reports=secondary_reports,
            comparisons=comparisons,
            video_segments=video_segments,
            ad_limits=ad_limits,
        ),
        notes=tuple(notes),
        removed_scope_ids=removed_scope_ids,
        removed_delivery_ids=removed_delivery_ids,
        removed_comparison_ids=removed_comparison_ids,
    )
