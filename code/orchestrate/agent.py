"""Deterministic per-case orchestration and real trace generation.

One request goes through the completed stages in order::

    CaseBundle -> CaseMetrics (4A) -> AllocationPlan (4B) -> FinalRow (4C)

A failure raises :class:`CampaignRunError` naming the case; a case is never
skipped and no fallback row is fabricated.

Trace format (``orchestrate.trace.v1``)
--------------------------------------
One JSON file per processed case, written as ``<case_id>.json``::

    {
      "schema": "orchestrate.trace.v1",
      "case_id": str, "campaign_id": str, "source": "scored" | "sample",
      "as_of": "YYYY-MM-DD", "decision_deadline": "YYYY-MM-DD",
      "objective": str, "budget_usd": "decimal string",
      "secondary": {"metric": str, "operator": str, "limit_pct": int},
      "inputs": {                          # every ID the case actually owned
        "scope_ids", "eligible_scope_ids", "client_ad_ids", "peer_ad_ids",
        "client_delivery_ids", "peer_delivery_ids", "outcome_report_ids",
        "secondary_report_ids", "comparison_ids", "video_segment_ids",
        "ad_limit_ids"
      },
      "metrics": [                          # Stage 4A, one entry per pair
        {"ad_variant_id", "scope_id",
         "primary": {"name", "value", "status"},
         "secondary": {"name", "value", "status", "meets_limit"},
         "evidence_ids"}
      ],
      "allocation": {                       # Stage 4B
        "policy": str,
        "allocations": [{"ad_variant_id", "scope_id", "allocation_usd",
                         "rank", "binding", "ad_cap_usd", "scope_cap_usd"}],
        "unallocated_budget_usd": "decimal string",
        "skips": [{"ad_variant_id", "scope_id", "reason", "detail"}]
      },
      "comparisons": [{"comparison_id", "status", "reason", "arm_ids"}],
      "evidence_refs": [{"source_id", "detail"}],
      "output": { the eight serialized contract fields }
    }

Numbers are exact decimal strings, never floats.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from orchestrate import tools
from orchestrate.allocation.models import AllocationPlan
from orchestrate.data import CaseBundle, DatasetStore
from orchestrate.metrics.models import CaseMetrics
from orchestrate.plan.models import FinalRow
from orchestrate.utils import jsonable

TRACE_SCHEMA = "orchestrate.trace.v1"


class CampaignRunError(RuntimeError):
    """A case failed. Carries the case ID and the original cause."""

    def __init__(self, case_id: str, cause: BaseException) -> None:
        self.case_id = case_id
        self.cause = cause
        super().__init__(f"case {case_id} failed: {cause!r}")


@dataclass(frozen=True, slots=True)
class CaseTrace:
    """One real per-case trace, stored as validated JSON text."""

    case_id: str
    campaign_id: str
    source: str
    payload_json: str

    def as_dict(self) -> dict:
        return json.loads(self.payload_json)


@dataclass(frozen=True, slots=True)
class CaseResult:
    """The final row and its trace for one request."""

    row: FinalRow
    trace: CaseTrace


@dataclass(frozen=True, slots=True)
class CampaignRun:
    """All results of one run, in request-file order."""

    source: str
    results: tuple[CaseResult, ...]

    @property
    def rows(self) -> tuple[FinalRow, ...]:
        return tuple(result.row for result in self.results)

    @property
    def traces(self) -> tuple[CaseTrace, ...]:
        return tuple(result.trace for result in self.results)


def build_trace(
    bundle: CaseBundle,
    metrics: CaseMetrics,
    plan: AllocationPlan,
    row: FinalRow,
    *,
    source: str,
) -> CaseTrace:
    """Assemble the documented trace from real stage outputs."""
    request = bundle.request
    payload = {
        "schema": TRACE_SCHEMA,
        "case_id": request.case_id,
        "campaign_id": request.campaign_id,
        "source": source,
        "as_of": request.as_of,
        "decision_deadline": request.decision_deadline,
        "objective": request.objective,
        "budget_usd": request.budget_usd,
        "secondary": {
            "metric": request.secondary_metric,
            "operator": request.secondary_operator,
            "limit_pct": request.secondary_limit_pct,
        },
        "inputs": {
            "scope_ids": tuple(scope.scope_id for scope in bundle.scopes),
            "eligible_scope_ids": tuple(
                scope.scope_id for scope in bundle.scopes if scope.eligible
            ),
            "client_ad_ids": tuple(ad.ad_id for ad in bundle.client_ads),
            "peer_ad_ids": tuple(ad.ad_id for ad in bundle.peer_ads),
            "client_delivery_ids": tuple(
                delivery.delivery_id for delivery in bundle.client_deliveries
            ),
            "peer_delivery_ids": tuple(
                delivery.delivery_id for delivery in bundle.peer_deliveries
            ),
            "outcome_report_ids": tuple(
                report.report_id for report in bundle.outcome_reports
            ),
            "secondary_report_ids": tuple(
                report.report_id for report in bundle.secondary_reports
            ),
            "comparison_ids": tuple(
                group.comparison_id for group in bundle.comparisons
            ),
            "video_segment_ids": tuple(
                segment.segment_report_id for segment in bundle.video_segments
            ),
            "ad_limit_ids": tuple(limit.limit_id for limit in bundle.ad_limits),
        },
        "metrics": [
            {
                "ad_variant_id": pair.pair.ad_id,
                "scope_id": pair.pair.scope_id,
                "primary": {
                    "name": pair.primary.name,
                    "value": pair.primary.value,
                    "status": pair.primary.status,
                },
                "secondary": {
                    "name": pair.secondary.name,
                    "value": pair.secondary.value,
                    "status": pair.secondary.status,
                    "meets_limit": pair.secondary.meets_limit,
                },
                "evidence_ids": pair.evidence_ids,
            }
            for pair in metrics.pairs
        ],
        "allocation": {
            "policy": plan.policy,
            "allocations": [
                {
                    "ad_variant_id": allocation.pair.ad_id,
                    "scope_id": allocation.pair.scope_id,
                    "allocation_usd": allocation.amount_usd,
                    "rank": allocation.rank,
                    "binding": allocation.binding,
                    "ad_cap_usd": allocation.ad_cap_usd,
                    "scope_cap_usd": allocation.scope_cap_usd,
                }
                for allocation in plan.allocations
            ],
            "unallocated_budget_usd": plan.unallocated_usd,
            "skips": [
                {
                    "ad_variant_id": skip.pair.ad_id,
                    "scope_id": skip.pair.scope_id,
                    "reason": skip.reason,
                    "detail": skip.detail,
                }
                for skip in plan.skips
            ],
        },
        "comparisons": [
            {
                "comparison_id": comparison.comparison_id,
                "status": comparison.status,
                "reason": comparison.reason,
                "arm_ids": tuple(arm.arm_id for arm in comparison.arms),
            }
            for comparison in metrics.comparisons
        ],
        "evidence_refs": [
            {"source_id": ref.source_id, "detail": ref.detail}
            for ref in row.evidence_refs
        ],
        "output": tools.output_record(row),
    }
    text = json.dumps(jsonable(payload), indent=2, ensure_ascii=False)
    return CaseTrace(
        case_id=request.case_id,
        campaign_id=request.campaign_id,
        source=source,
        payload_json=text,
    )


def run_case(
    store: DatasetStore, case_id: str, *, source: str = "scored"
) -> CaseResult:
    """Run one request through every stage and return its row and trace."""
    try:
        bundle = tools.load_case(store, case_id, source=source)
        metrics = tools.case_metrics(bundle)
        plan = tools.allocation(bundle, metrics)
        row = tools.final_row(bundle, metrics, plan)
    except Exception as error:
        raise CampaignRunError(case_id, error) from error
    return CaseResult(
        row=row,
        trace=build_trace(bundle, metrics, plan, row, source=source),
    )


def run_campaign(
    store: DatasetStore,
    *,
    source: str = "scored",
    case_ids: tuple[str, ...] | None = None,
) -> CampaignRun:
    """Run every request of one source, in order, stopping at the first failure."""
    ids = case_ids if case_ids is not None else tools.request_ids(store, source=source)
    return CampaignRun(
        source=source,
        results=tuple(run_case(store, case_id, source=source) for case_id in ids),
    )
