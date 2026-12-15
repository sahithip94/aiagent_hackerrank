"""Immutable records for the Stage 4C plan-presentation layer.

Stage 4C owns the four remaining output fields and the final eight-column row:
``creative_recommendations_json``, ``comparisons_json``, ``evidence_refs_json``
and ``rationale``. The allocation and metric fields are carried unchanged from
Stage 4B and Stage 4A.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from orchestrate.allocation.models import Allocation
from orchestrate.metrics.models import PairMetrics


@dataclass(frozen=True, slots=True)
class CreativeRecommendation:
    """One creative edit or test idea, grounded in a real record."""

    ad_variant_id: str | None
    element: str
    proposed_change: str
    reference: str | None = None
    reason: str | None = None
    source_id: str | None = None


@dataclass(frozen=True, slots=True)
class ComparisonEntry:
    """One analyzed A/B result or one proposed test."""

    status: str  # "analyzed" | "proposed"
    comparison_id: str | None
    arms: tuple[str, ...]
    varied: tuple[str, ...]
    held_fixed: tuple[str, ...]
    finding: str | None = None
    decision_rule: str | None = None
    estimated_cost_usd: Decimal | None = None
    available_for_test_usd: Decimal | None = None
    fits_budget: bool | None = None
    fits_deadline: bool | None = None


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    """One cited source record and the claim it supports."""

    source_id: str
    detail: str


@dataclass(frozen=True, slots=True)
class FinalRow:
    """The eight output fields for one request, before serialization."""

    case_id: str
    allocations: tuple[Allocation, ...]
    unallocated_usd: Decimal
    decision_metrics: tuple[PairMetrics, ...]
    creative_recommendations: tuple[CreativeRecommendation, ...]
    comparisons: tuple[ComparisonEntry, ...]
    evidence_refs: tuple[EvidenceRef, ...]
    rationale: str
