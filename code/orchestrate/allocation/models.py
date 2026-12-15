"""Immutable records for the Stage 4B allocation layer.

Allocation owns exactly two output fields: ``allocations_json`` and
``unallocated_budget_usd``. Every record keeps the audit information that
Stage 4C needs to explain a decision: the caps that applied, which constraint
was binding, and why each unfunded pair was skipped.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from orchestrate.metrics.models import PairKey


@dataclass(frozen=True, slots=True)
class AdCapRow:
    """One ad-limit history row, as seen by the allocator."""

    limit_id: str
    max_spend_usd: Decimal | None
    effective_on: date
    reported_on: date
    visible: bool
    latest: bool


@dataclass(frozen=True, slots=True)
class CapSelection:
    """The caps that apply to one pair at the cutoff.

    ``ad_cap_usd`` is the latest visible ad-limit amount (``None`` = no ad
    limit). ``scope_cap_usd`` is the scope's cap, shared by every ad on that
    scope (``None`` = no scope limit).
    """

    pair: PairKey
    ad_cap_usd: Decimal | None
    scope_cap_usd: Decimal | None
    rows: tuple[AdCapRow, ...]


@dataclass(frozen=True, slots=True)
class Allocation:
    """One funded pair."""

    pair: PairKey
    amount_usd: Decimal
    rank: int
    binding: str  # "ad_cap" | "scope_cap" | "budget" | "block" | "option_plan"
    ad_cap_usd: Decimal | None
    scope_cap_usd: Decimal | None


@dataclass(frozen=True, slots=True)
class SkipRecord:
    """Why a pair received nothing. Never dropped from the plan."""

    pair: PairKey
    reason: str
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class AllocationPlan:
    """The Stage 4B result for one request."""

    case_id: str
    objective: str
    budget_usd: Decimal
    allocations: tuple[Allocation, ...]
    unallocated_usd: Decimal
    skips: tuple[SkipRecord, ...]
    policy: str
    notes: tuple[str, ...] = ()
