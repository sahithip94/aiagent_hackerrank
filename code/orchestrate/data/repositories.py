"""Read-only views over the in-memory tables.

Each class answers questions about one table, and only by ID. There is no SQL
here and no connection: :class:`~orchestrate.data.store.DatasetStore` loads
every table once, and these repositories expose the resulting indexes.

Two naming rules matter:

* ``get_*`` / ``get`` means "this record must exist" and raises
  :class:`RecordNotFoundError` when it does not.
* ``find`` means "absence is normal" and returns ``None``.

One-to-many lookups return ``()`` for an ID with no related rows, because "no
reports yet" is a real state in this dataset, not an error.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Generic, TypeVar

from orchestrate.data.errors import DuplicateRecordError, RecordNotFoundError
from orchestrate.data.indexes import IndexedTable, group_by
from orchestrate.data.models import (
    AbTestRow,
    Ad,
    AdLimit,
    CaseScope,
    ComparisonArm,
    ComparisonGroup,
    Delivery,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
    VideoSegment,
)

T = TypeVar("T")


class RecordRepository(Generic[T]):
    """Shared behaviour for a table with one unique primary key."""

    def __init__(
        self,
        records: Iterable[T],
        *,
        kind: str,
        pk_field: str,
        source: str,
    ) -> None:
        self._kind = kind
        self._source = source
        self._table = IndexedTable(
            kind=kind,
            pk_field=pk_field,
            records=records,
            source=source,
        )

    def all(self) -> tuple[T, ...]:
        return self._table.all()

    def all_ids(self) -> tuple[str, ...]:
        """Every primary key, in source order."""
        return self._table.ids()

    def get(self, record_id: str) -> T:
        return self._table.get(record_id)

    def find(self, record_id: str) -> T | None:
        return self._table.find(record_id)

    def __len__(self) -> int:
        return len(self._table)

    def __contains__(self, record_id: object) -> bool:
        return record_id in self._table

    def __iter__(self):
        return iter(self._table)


class RequestRepository(RecordRepository[MarketingRequest]):
    """The scored (and optionally sample) marketing requests."""

    def __init__(self, records: Iterable[MarketingRequest], *, source: str) -> None:
        super().__init__(
            records, kind="case", pk_field="case_id", source=source
        )
        self._by_campaign: Mapping[str | None, tuple[MarketingRequest, ...]] = (
            group_by(self.all(), key=lambda request: request.campaign_id)
        )

    def for_campaign(self, campaign_id: str) -> tuple[MarketingRequest, ...]:
        return self._by_campaign.get(campaign_id, ())

    def campaign_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                campaign_id
                for campaign_id in self._by_campaign
                if campaign_id is not None
            )
        )


class CaseScopeRepository(RecordRepository[CaseScope]):
    """Audience/placement rows, including peer scopes with a NULL case ID."""

    def __init__(self, records: Iterable[CaseScope], *, source: str) -> None:
        super().__init__(
            records, kind="scope", pk_field="scope_id", source=source
        )
        self._by_case: Mapping[str | None, tuple[CaseScope, ...]] = group_by(
            self.all(), key=lambda scope: scope.case_id
        )

    def for_case(self, case_id: str) -> tuple[CaseScope, ...]:
        return self._by_case.get(case_id, ())

    def peer_scopes(self) -> tuple[CaseScope, ...]:
        """Scopes owned by no request (``case_id`` is NULL)."""
        return self._by_case.get(None, ())


class AdRepository(RecordRepository[Ad]):
    """Creative rows, client and peer alike, addressed by ``ad_id``."""

    def __init__(self, records: Iterable[Ad], *, source: str) -> None:
        super().__init__(records, kind="ad", pk_field="ad_id", source=source)
        self._by_campaign: Mapping[str | None, tuple[Ad, ...]] = group_by(
            self.all(), key=lambda ad: ad.campaign_id
        )

    def for_campaign(self, campaign_id: str) -> tuple[Ad, ...]:
        return self._by_campaign.get(campaign_id, ())


class DeliveryRepository(RecordRepository[Delivery]):
    """Ad-on-scope-on-date deliveries."""

    def __init__(self, records: Iterable[Delivery], *, source: str) -> None:
        super().__init__(
            records, kind="delivery", pk_field="delivery_id", source=source
        )
        self._by_scope: Mapping[str | None, tuple[Delivery, ...]] = group_by(
            self.all(), key=lambda delivery: delivery.scope_id
        )
        self._by_ad: Mapping[str | None, tuple[Delivery, ...]] = group_by(
            self.all(), key=lambda delivery: delivery.ad_id
        )

    def for_scope(self, scope_id: str) -> tuple[Delivery, ...]:
        return self._by_scope.get(scope_id, ())

    def for_ad(self, ad_id: str) -> tuple[Delivery, ...]:
        return self._by_ad.get(ad_id, ())


class OutcomeRepository(RecordRepository[OutcomeReport]):
    """Funnel and outcome snapshots, grouped by delivery.

    Reports inside a delivery are ordered by ``(reported_on, report_id)`` so
    snapshot history is chronological and stable. No report is dropped, and no
    "latest" choice is made here.
    """

    def __init__(self, records: Iterable[OutcomeReport], *, source: str) -> None:
        super().__init__(
            records, kind="outcome-report", pk_field="report_id", source=source
        )
        groups = group_by(self.all(), key=lambda report: report.delivery_id)
        self._by_delivery: Mapping[str | None, tuple[OutcomeReport, ...]] = {
            delivery_id: tuple(
                sorted(group, key=lambda report: (report.reported_on, report.report_id))
            )
            for delivery_id, group in groups.items()
        }

    def for_delivery(self, delivery_id: str) -> tuple[OutcomeReport, ...]:
        return self._by_delivery.get(delivery_id, ())


class SecondaryRepository(RecordRepository[SecondaryReport]):
    """Guardrail snapshots, grouped by delivery, chronological per delivery."""

    def __init__(self, records: Iterable[SecondaryReport], *, source: str) -> None:
        super().__init__(
            records,
            kind="secondary-report",
            pk_field="report_id",
            source=source,
        )
        groups = group_by(self.all(), key=lambda report: report.delivery_id)
        self._by_delivery: Mapping[str | None, tuple[SecondaryReport, ...]] = {
            delivery_id: tuple(
                sorted(group, key=lambda report: (report.reported_on, report.report_id))
            )
            for delivery_id, group in groups.items()
        }

    def for_delivery(self, delivery_id: str) -> tuple[SecondaryReport, ...]:
        return self._by_delivery.get(delivery_id, ())


class VideoSegmentRepository(RecordRepository[VideoSegment]):
    """Video segments, grouped by delivery and ordered by start time."""

    def __init__(self, records: Iterable[VideoSegment], *, source: str) -> None:
        super().__init__(
            records,
            kind="video-segment",
            pk_field="segment_report_id",
            source=source,
        )
        groups = group_by(self.all(), key=lambda segment: segment.delivery_id)
        self._by_delivery: Mapping[str | None, tuple[VideoSegment, ...]] = {
            delivery_id: tuple(
                sorted(
                    group,
                    key=lambda segment: (
                        segment.segment_start_ms,
                        segment.segment_report_id,
                    ),
                )
            )
            for delivery_id, group in groups.items()
        }

    def for_delivery(self, delivery_id: str) -> tuple[VideoSegment, ...]:
        return self._by_delivery.get(delivery_id, ())


class AdLimitRepository(RecordRepository[AdLimit]):
    """Ad-spend limits, preserving every historical row for a pair.

    A ``(scope_id, ad_id)`` pair commonly has several rows. They are returned
    in ``(effective_on, reported_on, limit_id)`` order. No row is selected,
    merged, or treated as "current".
    """

    def __init__(self, records: Iterable[AdLimit], *, source: str) -> None:
        ordered = tuple(
            sorted(
                records,
                key=lambda limit: (
                    limit.effective_on,
                    limit.reported_on,
                    limit.limit_id,
                ),
            )
        )
        super().__init__(
            ordered, kind="ad-limit", pk_field="limit_id", source=source
        )
        self._by_scope: Mapping[str | None, tuple[AdLimit, ...]] = group_by(
            ordered, key=lambda limit: limit.scope_id
        )
        pairs: dict[tuple[str, str], list[AdLimit]] = {}
        for limit in ordered:
            pairs.setdefault((limit.scope_id, limit.ad_id), []).append(limit)
        self._by_pair: Mapping[tuple[str, str], tuple[AdLimit, ...]] = {
            pair: tuple(rows) for pair, rows in pairs.items()
        }

    def for_pair(self, scope_id: str, ad_id: str) -> tuple[AdLimit, ...]:
        """Return the full history for one (scope, ad) pair, oldest first."""
        return self._by_pair.get((scope_id, ad_id), ())

    def for_scope(self, scope_id: str) -> tuple[AdLimit, ...]:
        return self._by_scope.get(scope_id, ())


def _build_comparison(
    comparison_id: str, rows: tuple[AbTestRow, ...]
) -> ComparisonGroup:
    """Group one comparison's rows into arms without losing any row."""
    by_arm: dict[str, list[AbTestRow]] = {}
    for row in rows:
        by_arm.setdefault(row.arm_id, []).append(row)
    arms = tuple(
        ComparisonArm(arm_id=arm_id, rows=tuple(by_arm[arm_id]))
        for arm_id in sorted(by_arm)
    )
    return ComparisonGroup(
        comparison_id=comparison_id,
        arms=arms,
        row_count=len(rows),
        distinct_arm_count=len(arms),
        assignment_methods=tuple(
            sorted({row.assignment_method for row in rows})
        ),
        changed_element=tuple(sorted({row.changed_element for row in rows})),
        held_fixed=tuple(sorted({row.held_fixed for row in rows})),
        reported_on=tuple(sorted({row.reported_on for row in rows})),
    )


class AbTestRepository:
    """A/B comparisons, grouped from rows and never collapsed by ID.

    The table's primary key is ``(comparison_id, arm_id, delivery_id)``, so
    three rows across two arms is a normal shape. Comparisons with fewer than
    two arms are preserved; :mod:`orchestrate.data.integrity` reports them as a
    warning, not corruption.
    """

    def __init__(self, *, rows: Iterable[AbTestRow], source: str) -> None:
        self._source = source
        self._rows = tuple(rows)
        self._order: list[str] = []
        self._groups: dict[str, ComparisonGroup] = {}
        self._by_delivery: dict[str, list[ComparisonGroup]] = {}

        seen: set[tuple[str, str, str]] = set()
        for row in self._rows:
            key = (row.comparison_id, row.arm_id, row.delivery_id)
            if key in seen:
                raise DuplicateRecordError(
                    kind="ab-test row",
                    record_id="/".join(key),
                    count=2,
                    source=source,
                )
            seen.add(key)

        grouped = group_by(self._rows, key=lambda row: row.comparison_id)
        for comparison_id, members in grouped.items():
            group = _build_comparison(comparison_id, members)
            self._groups[comparison_id] = group
            self._order.append(comparison_id)
            for delivery_id in dict.fromkeys(group.delivery_ids):
                self._by_delivery.setdefault(delivery_id, []).append(group)

        self._by_delivery: Mapping[str, tuple[ComparisonGroup, ...]] = {
            delivery_id: tuple(groups)
            for delivery_id, groups in self._by_delivery.items()
        }

    def get(self, comparison_id: str) -> ComparisonGroup:
        try:
            return self._groups[comparison_id]
        except KeyError:
            raise RecordNotFoundError(
                kind="comparison", record_id=comparison_id
            ) from None

    def find(self, comparison_id: str) -> ComparisonGroup | None:
        return self._groups.get(comparison_id)

    def all(self) -> tuple[ComparisonGroup, ...]:
        return tuple(self._groups[comparison_id] for comparison_id in self._order)

    def for_delivery(self, delivery_id: str) -> tuple[ComparisonGroup, ...]:
        return self._by_delivery.get(delivery_id, ())

    def rows(self) -> tuple[AbTestRow, ...]:
        """Every raw row, in source order."""
        return self._rows

    def __len__(self) -> int:
        return len(self._groups)
