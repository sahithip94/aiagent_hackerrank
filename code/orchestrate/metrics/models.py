"""Immutable records produced by the Stage 4A metric layer.

Every record is ``frozen`` and ``slots``-based, like the data-layer models. A
record never hides a rejected source row: the audit tuples keep every snapshot
that was considered, with a disposition and a reason.

Status vocabulary
-----------------
``confirmed``
    Every pooled delivery has a selected settled snapshot and the formula is
    fully determined.
``pending``
    At least one pooled delivery's selected snapshot is unsettled. The value is
    ``None``; settled subtotals are kept on the record, never presented as the
    total.
``unavailable``
    No usable value at the cutoff: no visible report, a zero denominator, an
    unparsed instruction, or an unresolved ad-limit.
``projected``
    The value is a forecast built from a signed quote.

``partial_window`` is defined by the output contract but is not emitted in
Stage 4A because no rule establishes when a value covers only part of its
window.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal

CONFIRMED = "confirmed"
PENDING = "pending"
UNAVAILABLE = "unavailable"
PROJECTED = "projected"
PARTIAL_WINDOW = "partial_window"  # defined by the contract; never emitted in 4A

# Snapshot dispositions.
SELECTED = "selected"
SUPERSEDED = "superseded"
AFTER_CUTOFF = "after_cutoff"
EXCLUDED_QUALITY = "excluded_quality"

# Ad-limit dispositions.
CANDIDATE = "candidate"
NOT_APPROVED = "not_approved"
AMBIGUOUS = "ambiguous"

# Comparison statuses.
USABLE = "usable"
NOT_OWNED = "not_owned"
PEER_CONTAMINATED = "peer_contaminated"

_TWO_PLACES = Decimal("0.01")


def quantize_2dp(value: Decimal) -> Decimal:
    """Round to two decimals with ``ROUND_HALF_EVEN``.

    The sample answers contain exact ``.125``/``.625`` ties, which rule out
    half-up rounding. Negative zero is normalised so equal values always
    serialise identically.
    """
    rounded = value.quantize(_TWO_PLACES, rounding=ROUND_HALF_EVEN)
    return Decimal("0.00") if rounded == 0 else rounded


@dataclass(frozen=True, slots=True)
class PairKey:
    """One ``(ad_id, scope_id)`` candidate pair."""

    ad_id: str
    scope_id: str

    @property
    def order(self) -> tuple[str, str]:
        return (self.scope_id, self.ad_id)


@dataclass(frozen=True, slots=True)
class SnapshotRef:
    """Identity and timing of one report snapshot."""

    report_id: str
    reported_on: date
    settles_on: date | None = None

    @property
    def order(self) -> tuple[date, str]:
        return (self.reported_on, self.report_id)


@dataclass(frozen=True, slots=True)
class SnapshotAudit:
    """One visible snapshot and what happened to it.

    ``disposition`` is one of :data:`SELECTED`, :data:`SUPERSEDED`,
    :data:`EXCLUDED_QUALITY` or :data:`AFTER_CUTOFF`. ``reason`` explains an
    exclusion; it is ``None`` for rows that were merely superseded by a newer
    snapshot.
    """

    ref: SnapshotRef
    delivery_id: str
    count: int | None = None
    numerator: int | None = None
    denominator: int | None = None
    window_days: int | None = None
    disposition: str = SELECTED
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class OutcomeEvidence:
    """Qualifying-outcome evidence for one delivery."""

    delivery_id: str
    selected: SnapshotAudit | None
    settled_subtotal: int
    pending: bool
    usable_total: int | None
    audit: tuple[SnapshotAudit, ...]


@dataclass(frozen=True, slots=True)
class SecondaryEvidence:
    """Guardrail evidence for one delivery."""

    delivery_id: str
    selected: SnapshotAudit | None
    settled_numerator: int
    settled_denominator: int
    pending: bool
    audit: tuple[SnapshotAudit, ...]


@dataclass(frozen=True, slots=True)
class MetricValue:
    """A primary metric value with its status."""

    name: str
    value: Decimal | None
    unit: str
    status: str


@dataclass(frozen=True, slots=True)
class SecondaryValue:
    """A guardrail value, its full-precision check, and the limit.

    ``value`` is the rounded presentation value. ``raw_value`` keeps full
    precision and is what ``meets_limit`` was decided on.
    """

    name: str
    value: Decimal | None
    raw_value: Decimal | None
    unit: str
    status: str
    operator: str
    limit: int
    meets_limit: bool | None
    numerator: int | None
    denominator: int | None
    window_days: int | None = None


@dataclass(frozen=True, slots=True)
class AdLimitAudit:
    """One ad-limit history row and how it was classified."""

    limit_id: str
    max_spend_usd: Decimal | None
    remaining_capacity: int | None
    effective_on: date
    reported_on: date
    visible: bool
    labels: tuple[str, ...]
    matched_text: tuple[str, ...]
    disposition: str


@dataclass(frozen=True, slots=True)
class AdLimitSelection:
    """The ad-limit rows for one pair and the one selected, if any."""

    ad_id: str
    scope_id: str
    chosen: AdLimitAudit | None
    status: str  # "resolved" | "ambiguous" | "none_visible"
    rows: tuple[AdLimitAudit, ...]
    reservation_usd: Decimal | None
    contribution_usd: Decimal | None
    resolved_by: str | None


@dataclass(frozen=True, slots=True)
class PairMetrics:
    """Everything Stage 4A knows about one candidate pair."""

    pair: PairKey
    spend_usd: Decimal
    qualifying_outcomes: int | None
    primary: MetricValue
    secondary: SecondaryValue
    evidence_ids: tuple[str, ...]
    outcome_evidence: tuple[OutcomeEvidence, ...]
    secondary_evidence: tuple[SecondaryEvidence, ...]
    settled_outcome_subtotal: int
    settled_secondary_numerator: int
    settled_secondary_denominator: int
    ad_limit: AdLimitSelection | None = None
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ArmMetrics:
    """One comparison arm, pooled over its deliveries."""

    arm_id: str
    delivery_ids: tuple[str, ...]
    spend_usd: Decimal
    qualifying_outcomes: int | None
    cost_per_outcome: Decimal | None
    secondary_numerator: int | None
    secondary_denominator: int | None
    secondary_value: Decimal | None
    pending: bool


@dataclass(frozen=True, slots=True)
class ComparisonEvidence:
    """A/B evidence qualified for one case. No winner is selected."""

    comparison_id: str
    status: str
    reason: str | None
    reported_on: date | None
    arms: tuple[ArmMetrics, ...]


@dataclass(frozen=True, slots=True)
class CaseMetrics:
    """The Stage 4A result for one request."""

    case_id: str
    campaign_id: str
    as_of: date
    objective: str
    secondary_metric: str
    pairs: tuple[PairMetrics, ...]
    comparisons: tuple[ComparisonEvidence, ...]
    audit: tuple[SnapshotAudit | AdLimitAudit, ...]
    notes: tuple[str, ...] = ()
