"""Typed, immutable records returned by the data layer.

Every class here mirrors one row of one source table. The fields keep the
original names and the original source ID, so a later stage can cite a record
without guessing where it came from.

Rules followed by every model
-----------------------------
* ``frozen=True`` and ``slots=True``: records cannot be edited after loading,
  and they are cheap in memory.
* Optional fields are ``| None`` when the source column allows NULL. The model
  follows the declared schema, not only today's values.
* No derived values. A report keeps ``numerator`` and ``denominator`` apart;
  no rate, no cost, no eligibility interpretation is stored.
* Money is :class:`decimal.Decimal`, never ``float``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class MarketingRequest:
    """One scored decision from ``marketing_requests.csv``."""

    case_id: str
    campaign_id: str
    question: str
    as_of: date
    decision_deadline: date
    budget_usd: Decimal
    objective: str
    success_event: str
    outcome_value_usd: Decimal | None
    incentive_cost_usd: Decimal | None
    secondary_metric: str
    secondary_operator: str
    secondary_limit_pct: int


@dataclass(frozen=True, slots=True)
class CaseScope:
    """One audience/placement row from ``case_scopes``.

    ``case_id`` is ``None`` for the peer scopes that belong to no request.
    ``eligible`` is also ``None`` on those peer rows: NULL means "not a client
    scope", which is different from ``False`` ("client scope that may not be
    booked"). Both are preserved exactly as stored.
    """

    scope_id: str
    case_id: str | None
    country: str
    region: str | None
    audience: str
    platform: str
    channel: str
    device: str | None
    os: str | None
    language: str | None
    age_band: str | None
    eligible: bool | None
    max_spend_usd: Decimal | None


@dataclass(frozen=True, slots=True)
class Ad:
    """One creative row from ``ads``.

    ``media_path`` keeps the raw cell, which may contain several
    newline-separated dataset-relative paths. Use
    :func:`orchestrate.data.media.split_media_paths` and
    :class:`orchestrate.data.media.MediaResolver` to read them safely.
    """

    ad_id: str
    campaign_id: str
    ad_copy: str | None
    cta: str | None
    media_path: str
    ad_source: str
    brand: str


@dataclass(frozen=True, slots=True)
class Delivery:
    """One ad-on-scope-on-date row from ``delivery_report``."""

    delivery_id: str
    scope_id: str
    delivery_date: date
    impressions: int
    clicks: int
    interactions: int | None
    video_starts: int | None
    spend_usd: Decimal
    ad_id: str


@dataclass(frozen=True, slots=True)
class OutcomeReport:
    """One funnel or outcome row from ``outcome_reports``.

    ``count`` is ``None`` while a report is still settling. ``settles_on`` is
    only present on those pending rows.
    """

    report_id: str
    delivery_id: str
    event: str
    stage: str
    count: int | None
    reported_on: date
    settles_on: date | None
    measurement_definition: str | None


@dataclass(frozen=True, slots=True)
class SecondaryReport:
    """One guardrail row from ``secondary_reports``.

    ``numerator`` is ``None`` while the report is pending. The denominator is
    always present. No rate is calculated here.
    """

    report_id: str
    delivery_id: str
    metric: str
    numerator: int | None
    denominator: int
    window_days: int
    reported_on: date
    settles_on: date | None


@dataclass(frozen=True, slots=True)
class AbTestRow:
    """One arm-delivery row from ``ab_tests``.

    The table's primary key is ``(comparison_id, arm_id, delivery_id)``, so a
    comparison may have more than two rows while still having two arms.
    Rows are never collapsed by ``comparison_id``.
    """

    comparison_id: str
    arm_id: str
    delivery_id: str
    assignment_method: str
    changed_element: str
    held_fixed: str
    reported_on: date


@dataclass(frozen=True, slots=True)
class ComparisonArm:
    """All rows that belong to one arm of one comparison."""

    arm_id: str
    rows: tuple[AbTestRow, ...]

    @property
    def delivery_ids(self) -> tuple[str, ...]:
        return tuple(row.delivery_id for row in self.rows)


@dataclass(frozen=True, slots=True)
class ComparisonGroup:
    """One A/B comparison, preserving every row and every arm.

    ``distinct_arm_count`` and ``row_count`` describe the observed shape. They
    are facts, not a verdict: Stage 4 decides whether the comparison is usable.
    Text values are tuples of the distinct strings observed in the group, so a
    row that disagrees with its siblings is preserved rather than overwritten.
    """

    comparison_id: str
    arms: tuple[ComparisonArm, ...]
    row_count: int
    distinct_arm_count: int
    assignment_methods: tuple[str, ...]
    changed_element: tuple[str, ...]
    held_fixed: tuple[str, ...]
    reported_on: tuple[date, ...]

    @property
    def arm_ids(self) -> tuple[str, ...]:
        return tuple(arm.arm_id for arm in self.arms)

    @property
    def delivery_ids(self) -> tuple[str, ...]:
        return tuple(row.delivery_id for arm in self.arms for row in arm.rows)


@dataclass(frozen=True, slots=True)
class VideoSegment:
    """One timestamped segment from ``video_segment_metrics``."""

    segment_report_id: str
    delivery_id: str
    segment_start_ms: int
    segment_end_ms: int
    playbacks_at_start: int
    playbacks_at_end: int
    cta_clicks: int | None
    reported_on: date


@dataclass(frozen=True, slots=True)
class AdLimit:
    """One ad-specific limit row from ``ad_limits``.

    A ``(scope_id, ad_id)`` pair can have several rows: they form a history.
    This model keeps one row only; grouping and ordering happen in the
    repository. No rule about which row "wins" is applied here.
    """

    limit_id: str
    scope_id: str
    ad_id: str
    max_spend_usd: Decimal | None
    remaining_capacity: int | None
    effective_on: date
    reported_on: date
    reason: str


@dataclass(frozen=True, slots=True)
class CampaignBrief:
    """A parsed campaign brief.

    ``sections`` preserves the Markdown headings and bodies in file order, so
    wording that the parser does not need today is not lost.
    """

    campaign_id: str
    title: str
    about: str
    primary_metric: str
    qualifying_outcome: str
    total_budget_usd: Decimal
    testing_allowance_usd: Decimal
    decision_deadline_rule: str
    sections: tuple[tuple[str, str], ...]
    source_path: str


@dataclass(frozen=True, slots=True)
class SourceRef:
    """A pointer to one source record, used later for evidence citations.

    ``kind`` is the table or file family (``"delivery"``, ``"scope"``,
    ``"outcome-report"``, ...) and ``record_id`` is the untouched source ID.
    """

    kind: str
    record_id: str
