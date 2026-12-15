"""Assemble and serialize the final eight-column output row.

The metric and allocation fields are carried unchanged from Stage 4A and 4B.
This module adds the four Stage 4C fields, builds the evidence index, and
validates the row before anything can be written to ``output.csv``.

JSON cells are serialized with an exact Decimal-aware writer: money never
passes through ``float``.
"""

from __future__ import annotations

import json
from decimal import Decimal

from orchestrate.data.bundle import CaseBundle
from orchestrate.data.store import DatasetStore
from orchestrate.metrics.case import build_case_metrics
from orchestrate.metrics.models import CaseMetrics, PairMetrics, quantize_2dp

from orchestrate.allocation.case import build_allocation
from orchestrate.allocation.models import (
    Allocation,
    AllocationPlan,
)

from orchestrate.plan.citations import CitationIndex, build_citation_index
from orchestrate.plan.comparisons import comparison_entries
from orchestrate.plan.creative import creative_recommendations
from orchestrate.plan.models import (
    ComparisonEntry,
    CreativeRecommendation,
    EvidenceRef,
    FinalRow,
)
from orchestrate.plan.narrative import build_rationale

HEADER = (
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
)


class PlanError(ValueError):
    """Raised when a final row is internally inconsistent."""


# ---------------------------------------------------------------------------
# Exact JSON serialization
# ---------------------------------------------------------------------------


def _json_number(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def to_json(value) -> str:
    """Serialize a tree exactly, keeping Decimal as a JSON number."""
    if isinstance(value, Decimal):
        return _json_number(value)
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(
                f"{json.dumps(str(key), ensure_ascii=False)}:{to_json(item)}"
                for key, item in value.items()
            )
            + "}"
        )
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(to_json(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Object shapes from the output contract
# ---------------------------------------------------------------------------


def allocation_object(allocation: Allocation) -> dict:
    return {
        "ad_variant_id": allocation.pair.ad_id,
        "scope": {"scope_id": allocation.pair.scope_id},
        "allocation_usd": allocation.amount_usd,
    }


def metric_object(pair: PairMetrics) -> dict:
    return {
        "ad_variant_id": pair.pair.ad_id,
        "scope": {"scope_id": pair.pair.scope_id},
        "primary": {
            "name": pair.primary.name,
            "value": pair.primary.value,
            "unit": pair.primary.unit,
            "status": pair.primary.status,
        },
        "secondary": {
            "name": pair.secondary.name,
            "value": pair.secondary.value,
            "unit": pair.secondary.unit,
            "status": pair.secondary.status,
            "operator": pair.secondary.operator,
            "limit": pair.secondary.limit,
            "meets_limit": pair.secondary.meets_limit,
        },
    }


def creative_object(recommendation: CreativeRecommendation) -> dict:
    item = {
        "ad_variant_id": recommendation.ad_variant_id,
        "element": recommendation.element,
        "proposed_change": recommendation.proposed_change,
    }
    if recommendation.reference is not None:
        item["reference"] = recommendation.reference
    if recommendation.reason is not None:
        item["reason"] = recommendation.reason
    if recommendation.source_id is not None:
        item["source_id"] = recommendation.source_id
    return item


def comparison_object(entry: ComparisonEntry) -> dict:
    item = {
        "status": entry.status,
        "comparison_id": entry.comparison_id,
        "arms": list(entry.arms),
        "varied": list(entry.varied),
        "held_fixed": list(entry.held_fixed),
    }
    if entry.finding is not None:
        item["finding"] = entry.finding
    if entry.decision_rule is not None:
        item["decision_rule"] = entry.decision_rule
    if entry.estimated_cost_usd is not None:
        item["estimated_cost_usd"] = entry.estimated_cost_usd
    if entry.available_for_test_usd is not None:
        item["available_for_test_usd"] = entry.available_for_test_usd
    if entry.fits_budget is not None:
        item["fits_budget"] = entry.fits_budget
    if entry.fits_deadline is not None:
        item["fits_deadline"] = entry.fits_deadline
    return item


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------


def _money(value: Decimal) -> str:
    return "$" + format(value.normalize(), "f")


def _evidence_refs(
    bundle: CaseBundle,
    metrics: CaseMetrics,
    plan: AllocationPlan,
    creative: tuple[CreativeRecommendation, ...],
    comparisons: tuple[ComparisonEntry, ...],
) -> tuple[EvidenceRef, ...]:
    request = bundle.request
    refs: list[EvidenceRef] = [
        EvidenceRef(
            source_id=request.case_id,
            detail=(
                f"{request.objective}; budget {_money(request.budget_usd)}; "
                f"cutoff {request.as_of.isoformat()}; guardrail "
                f"{request.secondary_operator} {request.secondary_limit_pct}%"
            ),
        )
    ]

    for pair in metrics.pairs:
        for evidence in pair.outcome_evidence:
            selected = evidence.selected
            if selected is None:
                continue
            refs.append(
                EvidenceRef(
                    source_id=selected.ref.report_id,
                    detail=(
                        f"{pair.pair.ad_id} qualifying outcome pending"
                        if selected.count is None
                        else f"{pair.pair.ad_id} produced {selected.count} qualifying outcomes"
                    ),
                )
            )
        for evidence in pair.secondary_evidence:
            selected = evidence.selected
            if selected is None:
                continue
            if selected.numerator is None:
                detail = f"{pair.pair.ad_id} {pair.secondary.name} pending"
            else:
                rate = quantize_2dp(
                    Decimal(selected.numerator)
                    * 100
                    / Decimal(selected.denominator)
                )
                detail = (
                    f"{pair.pair.ad_id} {pair.secondary.name}: "
                    f"{selected.numerator}/{selected.denominator} = {rate}%"
                )
            refs.append(EvidenceRef(source_id=selected.ref.report_id, detail=detail))

    for allocation in plan.allocations:
        for delivery in bundle.client_deliveries:
            if (
                delivery.ad_id != allocation.pair.ad_id
                or delivery.scope_id != allocation.pair.scope_id
                or delivery.delivery_date > request.as_of
            ):
                continue
            refs.append(
                EvidenceRef(
                    source_id=delivery.delivery_id,
                    detail=(
                        f"{delivery.ad_id} ran in {_region(bundle, delivery.scope_id)} "
                        f"on {delivery.delivery_date.isoformat()}: "
                        f"{_money(delivery.spend_usd)} spent, "
                        f"{delivery.impressions} impressions, {delivery.clicks} clicks"
                    ),
                )
            )
        scope = next(
            (item for item in bundle.scopes if item.scope_id == allocation.pair.scope_id),
            None,
        )
        if scope is not None:
            cap = (
                "no spend cap"
                if scope.max_spend_usd is None
                else f"spend cap {_money(scope.max_spend_usd)}"
            )
            refs.append(
                EvidenceRef(
                    source_id=scope.scope_id,
                    detail=f"Eligible placement in {scope.region or scope.country}. {cap}.",
                )
            )
        visible_limits = [
            limit
            for limit in bundle.ad_limits
            if limit.scope_id == allocation.pair.scope_id
            and limit.ad_id == allocation.pair.ad_id
            and limit.effective_on <= request.as_of
            and limit.reported_on <= request.as_of
        ]
        if visible_limits and allocation.ad_cap_usd is not None:
            governing = max(
                visible_limits,
                key=lambda limit: (limit.effective_on, limit.reported_on, limit.limit_id),
            )
            refs.append(
                EvidenceRef(
                    source_id=governing.limit_id,
                    detail=(
                        f"{allocation.pair.ad_id} is capped at "
                        f"{_money(allocation.ad_cap_usd)} on this placement"
                    ),
                )
            )

    groups = {group.comparison_id: group for group in bundle.comparisons}
    for entry in comparisons:
        if entry.status != "analyzed" or entry.comparison_id is None:
            continue
        group = groups.get(entry.comparison_id)
        changed = ", ".join(group.changed_element) if group else "comparison"
        refs.append(
            EvidenceRef(
                source_id=entry.comparison_id,
                detail=f"Completed comparison: {changed}",
            )
        )

    for recommendation in creative:
        if recommendation.source_id is None:
            continue
        segment = next(
            (
                item
                for item in bundle.video_segments
                if item.segment_report_id == recommendation.source_id
            ),
            None,
        )
        if segment is not None:
            detail = (
                f"{segment.playbacks_at_start} playbacks and "
                f"{segment.cta_clicks or 0} CTA clicks from "
                f"{segment.segment_start_ms / 1000:g}s in {segment.delivery_id}"
            )
        else:
            detail = "Ad copy and linked creative used for the recommendation"
        refs.append(EvidenceRef(source_id=recommendation.source_id, detail=detail))

    deduped: list[EvidenceRef] = []
    seen: set[str] = set()
    for ref in refs:
        if ref.source_id in seen:
            continue
        seen.add(ref.source_id)
        deduped.append(ref)
    return tuple(deduped)


def _region(bundle: CaseBundle, scope_id: str) -> str:
    for scope in bundle.scopes:
        if scope.scope_id == scope_id:
            return scope.region or scope.country
    return scope_id


# ---------------------------------------------------------------------------
# Assembly and validation
# ---------------------------------------------------------------------------


def final_row_to_output(row: FinalRow) -> dict[str, str]:
    """Serialize one row to the eight contract columns."""
    return {
        "case_id": row.case_id,
        "allocations_json": to_json(
            [allocation_object(item) for item in row.allocations]
        ),
        "unallocated_budget_usd": to_json(row.unallocated_usd),
        "decision_metrics_json": to_json(
            [metric_object(item) for item in row.decision_metrics]
        ),
        "creative_recommendations_json": to_json(
            [creative_object(item) for item in row.creative_recommendations]
        ),
        "comparisons_json": to_json(
            [comparison_object(item) for item in row.comparisons]
        ),
        "evidence_refs_json": to_json(
            [
                {"source_id": ref.source_id, "detail": ref.detail}
                for ref in row.evidence_refs
            ]
        ),
        "rationale": row.rationale,
    }


def validate_row(
    row: FinalRow, bundle: CaseBundle, index: CitationIndex | None = None
) -> tuple[str, ...]:
    """Return every consistency problem found in one row (empty = valid)."""
    problems: list[str] = []
    index = index or build_citation_index(bundle)
    request = bundle.request

    total = sum(
        (allocation.amount_usd for allocation in row.allocations), Decimal("0")
    )
    if total + row.unallocated_usd != request.budget_usd:
        problems.append(
            f"budget: {total} + {row.unallocated_usd} != {request.budget_usd}"
        )
    if row.unallocated_usd < 0:
        problems.append("unallocated budget is negative")

    known_pairs = {pair.pair for pair in row.decision_metrics}
    for allocation in row.allocations:
        if allocation.pair not in known_pairs:
            problems.append(f"allocated pair {allocation.pair} has no metric")
        if allocation.amount_usd <= 0:
            problems.append(f"non-positive allocation for {allocation.pair}")

    for ref in row.evidence_refs:
        if not index.has(ref.source_id):
            problems.append(f"uncitable evidence id {ref.source_id}")
    for recommendation in row.creative_recommendations:
        if recommendation.source_id and not index.has(recommendation.source_id):
            problems.append(
                f"uncitable creative source {recommendation.source_id}"
            )

    for entry in row.comparisons:
        if entry.status == "analyzed":
            if entry.comparison_id is None:
                problems.append("analyzed comparison without an id")
        elif entry.status == "proposed":
            if entry.comparison_id is not None:
                problems.append("proposed comparison must have a null id")
            if not entry.decision_rule:
                problems.append("proposed comparison without a decision rule")
        else:
            problems.append(f"unknown comparison status {entry.status}")

    if not row.rationale.strip():
        problems.append("empty rationale")
    return tuple(problems)


def build_final_row(
    bundle: CaseBundle,
    metrics: CaseMetrics | None = None,
    plan: AllocationPlan | None = None,
) -> FinalRow:
    """Build and validate one final row."""
    if metrics is None:
        metrics = build_case_metrics(bundle)
    if plan is None:
        plan = build_allocation(bundle, metrics)

    creative = creative_recommendations(bundle, metrics, plan)
    comparisons = comparison_entries(bundle, metrics, plan, creative)
    refs = _evidence_refs(bundle, metrics, plan, creative, comparisons)
    row = FinalRow(
        case_id=bundle.request.case_id,
        allocations=plan.allocations,
        unallocated_usd=plan.unallocated_usd,
        decision_metrics=metrics.pairs,
        creative_recommendations=creative,
        comparisons=comparisons,
        evidence_refs=refs,
        rationale=build_rationale(bundle, metrics, plan, comparisons),
    )
    problems = validate_row(row, bundle)
    if problems:
        raise PlanError(
            f"{row.case_id}: " + "; ".join(problems)
        )
    return row


def build_final_rows(
    store: DatasetStore, *, source: str = "scored"
) -> tuple[FinalRow, ...]:
    """Build every final row for one request source, in request-file order."""
    case_ids = store.case_ids() if source == "scored" else store.sample_case_ids()
    return tuple(
        build_final_row(store.bundle(case_id, source=source))
        for case_id in case_ids
    )
