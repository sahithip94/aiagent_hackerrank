"""Public surface of the Stage 4C plan-presentation layer.

Stage 4C owns the four remaining output fields and the validated final row.
"""

from __future__ import annotations

from orchestrate.plan.citations import (
    CitationError,
    CitationIndex,
    build_citation_index,
)
from orchestrate.plan.comparisons import comparison_entries
from orchestrate.plan.creative import (
    asks_for_creative,
    creative_recommendations,
    format_interval,
    format_timestamp,
)
from orchestrate.plan.models import (
    ComparisonEntry,
    CreativeRecommendation,
    EvidenceRef,
    FinalRow,
)
from orchestrate.plan.narrative import build_rationale
from orchestrate.plan.row import (
    HEADER,
    PlanError,
    allocation_object,
    build_final_row,
    build_final_rows,
    comparison_object,
    creative_object,
    final_row_to_output,
    metric_object,
    to_json,
    validate_row,
)

__all__ = [
    "CitationError",
    "CitationIndex",
    "ComparisonEntry",
    "CreativeRecommendation",
    "EvidenceRef",
    "FinalRow",
    "HEADER",
    "PlanError",
    "allocation_object",
    "asks_for_creative",
    "build_citation_index",
    "build_final_row",
    "build_final_rows",
    "build_rationale",
    "comparison_entries",
    "comparison_object",
    "creative_object",
    "creative_recommendations",
    "final_row_to_output",
    "format_interval",
    "format_timestamp",
    "metric_object",
    "to_json",
    "validate_row",
]
