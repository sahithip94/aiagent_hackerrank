"""Load the dataset once into typed, indexed, read-only memory.

Why eager loading
-----------------
The dataset is small (about 12,000 rows across eight tables) and every scored
case needs several tables at once. Reading each table once at startup and
building Python indexes in :mod:`orchestrate.data.repositories` is simpler and
faster than running dozens of SQL joins per case, and it keeps all filtering
logic in one place instead of scattering SQL through the decision code.

After :meth:`DatasetStore.load` returns, no SQL is executed. The SQLite
connections are closed; the repositories serve immutable records from memory.

Read-only guarantee
-------------------
Each database is opened by :class:`~orchestrate.data.database.Database` with
SQLite's ``mode=ro`` URI flag and ``PRAGMA query_only``, and is closed as soon as
the table has been read. The official dataset is never written to.

Failure policy
--------------
* Missing required file, wrong schema, unparsable cell, duplicate key: raise
  immediately, naming the file/table/column/record.
* Broken relationships, unsafe media paths: raise one aggregate integrity
  error after all checks have run.
* Unusual-but-usable shapes and missing media files: recorded as warnings on
  :attr:`DatasetStore.integrity`; loading continues.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal, TypeVar

from orchestrate.data.briefs import load_briefs
from orchestrate.data.bundle import CaseBundle, assemble_case
from orchestrate.data.csv_source import load_requests, load_sample_requests
from orchestrate.data.database import (
    INTEGER_AFFINITY,
    MONEY_AFFINITY,
    TEXT_AFFINITY,
    ColumnSpec,
    Database,
    TableSpec,
)
from orchestrate.data.errors import (
    DataFormatError,
    DataLayerError,
    DatasetNotFoundError,
)
from orchestrate.data.integrity import IntegrityReport, validate_dataset
from orchestrate.data.media import MediaResolver
from orchestrate.data.models import (
    AbTestRow,
    Ad,
    AdLimit,
    CampaignBrief,
    CaseScope,
    Delivery,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
    VideoSegment,
)
from orchestrate.data.normalize import (
    optional_text,
    parse_date,
    parse_flag,
    parse_int,
    parse_money,
    required_text,
)
from orchestrate.data.repositories import (
    AbTestRepository,
    AdLimitRepository,
    AdRepository,
    CaseScopeRepository,
    DeliveryRepository,
    OutcomeRepository,
    RequestRepository,
    SecondaryRepository,
    VideoSegmentRepository,
)

T = TypeVar("T")

#: Ad sources defined by the dataset contract.
AD_SOURCES = frozenset({"campaign", "peer"})

REQUESTS_FILE = "marketing_requests.csv"
SAMPLE_REQUESTS_FILE = "sample_marketing_requests.csv"
BRIEFS_DIR = "campaign_briefs"
MEDIA_DIR = "media"

CASE_SCOPES_SPEC = TableSpec(
    table="case_scopes",
    columns=(
        ColumnSpec("scope_id", TEXT_AFFINITY),
        ColumnSpec("case_id", TEXT_AFFINITY),
        ColumnSpec("country", TEXT_AFFINITY),
        ColumnSpec("region", TEXT_AFFINITY),
        ColumnSpec("audience", TEXT_AFFINITY),
        ColumnSpec("platform", TEXT_AFFINITY),
        ColumnSpec("channel", TEXT_AFFINITY),
        ColumnSpec("device", TEXT_AFFINITY),
        ColumnSpec("os", TEXT_AFFINITY),
        ColumnSpec("language", TEXT_AFFINITY),
        ColumnSpec("age_band", TEXT_AFFINITY),
        ColumnSpec("eligible", INTEGER_AFFINITY),
        ColumnSpec("max_spend_usd", MONEY_AFFINITY),
    ),
)

ADS_SPEC = TableSpec(
    table="ads",
    columns=(
        ColumnSpec("ad_id", TEXT_AFFINITY),
        ColumnSpec("campaign_id", TEXT_AFFINITY),
        ColumnSpec("ad_copy", TEXT_AFFINITY),
        ColumnSpec("cta", TEXT_AFFINITY),
        ColumnSpec("media_path", TEXT_AFFINITY),
        ColumnSpec("ad_source", TEXT_AFFINITY),
        ColumnSpec("brand", TEXT_AFFINITY),
    ),
)

DELIVERY_SPEC = TableSpec(
    table="delivery_report",
    columns=(
        ColumnSpec("delivery_id", TEXT_AFFINITY),
        ColumnSpec("scope_id", TEXT_AFFINITY),
        ColumnSpec("delivery_date", TEXT_AFFINITY),
        ColumnSpec("impressions", INTEGER_AFFINITY),
        ColumnSpec("clicks", INTEGER_AFFINITY),
        ColumnSpec("interactions", INTEGER_AFFINITY),
        ColumnSpec("video_starts", INTEGER_AFFINITY),
        ColumnSpec("spend_usd", MONEY_AFFINITY),
        ColumnSpec("ad_id", TEXT_AFFINITY),
    ),
)

OUTCOME_SPEC = TableSpec(
    table="outcome_reports",
    columns=(
        ColumnSpec("report_id", TEXT_AFFINITY),
        ColumnSpec("delivery_id", TEXT_AFFINITY),
        ColumnSpec("event", TEXT_AFFINITY),
        ColumnSpec("stage", TEXT_AFFINITY),
        ColumnSpec("count", INTEGER_AFFINITY),
        ColumnSpec("reported_on", TEXT_AFFINITY),
        ColumnSpec("settles_on", TEXT_AFFINITY),
        ColumnSpec("measurement_definition", TEXT_AFFINITY),
    ),
)

SECONDARY_SPEC = TableSpec(
    table="secondary_reports",
    columns=(
        ColumnSpec("report_id", TEXT_AFFINITY),
        ColumnSpec("delivery_id", TEXT_AFFINITY),
        ColumnSpec("metric", TEXT_AFFINITY),
        ColumnSpec("numerator", INTEGER_AFFINITY),
        ColumnSpec("denominator", INTEGER_AFFINITY),
        ColumnSpec("window_days", INTEGER_AFFINITY),
        ColumnSpec("reported_on", TEXT_AFFINITY),
        ColumnSpec("settles_on", TEXT_AFFINITY),
    ),
)

AB_TESTS_SPEC = TableSpec(
    table="ab_tests",
    columns=(
        ColumnSpec("comparison_id", TEXT_AFFINITY),
        ColumnSpec("arm_id", TEXT_AFFINITY),
        ColumnSpec("delivery_id", TEXT_AFFINITY),
        ColumnSpec("assignment_method", TEXT_AFFINITY),
        ColumnSpec("changed_element", TEXT_AFFINITY),
        ColumnSpec("held_fixed", TEXT_AFFINITY),
        ColumnSpec("reported_on", TEXT_AFFINITY),
    ),
)

VIDEO_SEGMENTS_SPEC = TableSpec(
    table="video_segment_metrics",
    columns=(
        ColumnSpec("segment_report_id", TEXT_AFFINITY),
        ColumnSpec("delivery_id", TEXT_AFFINITY),
        ColumnSpec("segment_start_ms", INTEGER_AFFINITY),
        ColumnSpec("segment_end_ms", INTEGER_AFFINITY),
        ColumnSpec("playbacks_at_start", INTEGER_AFFINITY),
        ColumnSpec("playbacks_at_end", INTEGER_AFFINITY),
        ColumnSpec("cta_clicks", INTEGER_AFFINITY),
        ColumnSpec("reported_on", TEXT_AFFINITY),
    ),
)

AD_LIMITS_SPEC = TableSpec(
    table="ad_limits",
    columns=(
        ColumnSpec("limit_id", TEXT_AFFINITY),
        ColumnSpec("scope_id", TEXT_AFFINITY),
        ColumnSpec("ad_id", TEXT_AFFINITY),
        ColumnSpec("max_spend_usd", MONEY_AFFINITY),
        ColumnSpec("remaining_capacity", INTEGER_AFFINITY),
        ColumnSpec("effective_on", TEXT_AFFINITY),
        ColumnSpec("reported_on", TEXT_AFFINITY),
        ColumnSpec("reason", TEXT_AFFINITY),
    ),
)


class _Row:
    """One SQLite row with conversion helpers that keep error context.

    ``record_id`` is the primary key of the row being converted; it is quoted in
    a :class:`DataFormatError` so a bad cell can be found without a SQL client.
    """

    __slots__ = ("_row", "_source", "_record_id")

    def __init__(self, row: sqlite3.Row, source: str, record_id: str) -> None:
        self._row = row
        self._source = source
        self._record_id = record_id

    def text(self, column: str, *, optional: bool = False) -> str | None:
        parser = optional_text if optional else required_text
        return parser(
            self._row[column],
            source=self._source,
            column=column,
            row=self._record_id,
        )

    def literal_text(self, column: str) -> str:
        """Text that may be an empty string but must be a string."""
        value = self._row[column]
        if not isinstance(value, str):
            raise DataFormatError(
                source=self._source,
                column=column,
                row=self._record_id,
                value=value,
                reason="expected text (empty allowed)",
            )
        return value

    def integer(
        self, column: str, *, nullable: bool = False, minimum: int | None = 0
    ) -> int | None:
        return parse_int(
            self._row[column],
            source=self._source,
            column=column,
            row=self._record_id,
            nullable=nullable,
            minimum=minimum,
        )

    def flag(self, column: str, *, nullable: bool = False) -> bool | None:
        return parse_flag(
            self._row[column],
            source=self._source,
            column=column,
            row=self._record_id,
            nullable=nullable,
        )

    def money(
        self, column: str, *, nullable: bool = False, minimum: Decimal | None = None
    ) -> Decimal | None:
        return parse_money(
            self._row[column],
            source=self._source,
            column=column,
            row=self._record_id,
            nullable=nullable,
            minimum=minimum,
        )

    def date(self, column: str, *, nullable: bool = False) -> date | None:
        return parse_date(
            self._row[column],
            source=self._source,
            column=column,
            row=self._record_id,
            nullable=nullable,
        )


def _convert_case_scope(row: sqlite3.Row, source: str) -> CaseScope:
    record = _Row(row, source, str(row["scope_id"]))
    return CaseScope(
        scope_id=record.text("scope_id"),  # type: ignore[arg-type]
        case_id=record.text("case_id", optional=True),
        country=record.text("country"),  # type: ignore[arg-type]
        region=record.text("region", optional=True),
        audience=record.text("audience"),  # type: ignore[arg-type]
        platform=record.text("platform"),  # type: ignore[arg-type]
        channel=record.text("channel"),  # type: ignore[arg-type]
        device=record.text("device", optional=True),
        os=record.text("os", optional=True),
        language=record.text("language", optional=True),
        age_band=record.text("age_band", optional=True),
        eligible=record.flag("eligible", nullable=True),
        max_spend_usd=record.money("max_spend_usd", nullable=True, minimum=Decimal("0")),
    )


def _convert_ad(row: sqlite3.Row, source: str) -> Ad:
    record = _Row(row, source, str(row["ad_id"]))
    ad_source = record.text("ad_source")
    if ad_source not in AD_SOURCES:
        raise DataFormatError(
            source=source,
            column="ad_source",
            row=str(row["ad_id"]),
            value=ad_source,
            reason=f"expected one of {sorted(AD_SOURCES)}",
        )
    return Ad(
        ad_id=record.text("ad_id"),  # type: ignore[arg-type]
        campaign_id=record.text("campaign_id"),  # type: ignore[arg-type]
        ad_copy=record.text("ad_copy", optional=True),
        cta=record.text("cta", optional=True),
        media_path=record.literal_text("media_path"),
        ad_source=ad_source,  # type: ignore[arg-type]
        brand=record.text("brand"),  # type: ignore[arg-type]
    )


def _convert_delivery(row: sqlite3.Row, source: str) -> Delivery:
    record = _Row(row, source, str(row["delivery_id"]))
    return Delivery(
        delivery_id=record.text("delivery_id"),  # type: ignore[arg-type]
        scope_id=record.text("scope_id"),  # type: ignore[arg-type]
        delivery_date=record.date("delivery_date"),  # type: ignore[arg-type]
        impressions=record.integer("impressions"),  # type: ignore[arg-type]
        clicks=record.integer("clicks"),  # type: ignore[arg-type]
        interactions=record.integer("interactions", nullable=True),
        video_starts=record.integer("video_starts", nullable=True),
        spend_usd=record.money("spend_usd", minimum=Decimal("0")),  # type: ignore[arg-type]
        ad_id=record.text("ad_id"),  # type: ignore[arg-type]
    )


def _convert_outcome(row: sqlite3.Row, source: str) -> OutcomeReport:
    record = _Row(row, source, str(row["report_id"]))
    return OutcomeReport(
        report_id=record.text("report_id"),  # type: ignore[arg-type]
        delivery_id=record.text("delivery_id"),  # type: ignore[arg-type]
        event=record.text("event"),  # type: ignore[arg-type]
        stage=record.text("stage"),  # type: ignore[arg-type]
        count=record.integer("count", nullable=True),
        reported_on=record.date("reported_on"),  # type: ignore[arg-type]
        settles_on=record.date("settles_on", nullable=True),
        measurement_definition=record.text("measurement_definition", optional=True),
    )


def _convert_secondary(row: sqlite3.Row, source: str) -> SecondaryReport:
    record = _Row(row, source, str(row["report_id"]))
    return SecondaryReport(
        report_id=record.text("report_id"),  # type: ignore[arg-type]
        delivery_id=record.text("delivery_id"),  # type: ignore[arg-type]
        metric=record.text("metric"),  # type: ignore[arg-type]
        numerator=record.integer("numerator", nullable=True),
        denominator=record.integer("denominator"),  # type: ignore[arg-type]
        window_days=record.integer("window_days"),  # type: ignore[arg-type]
        reported_on=record.date("reported_on"),  # type: ignore[arg-type]
        settles_on=record.date("settles_on", nullable=True),
    )


def _convert_ab_row(row: sqlite3.Row, source: str) -> AbTestRow:
    comparison_id = str(row["comparison_id"])
    arm_id = str(row["arm_id"])
    record = _Row(row, source, f"{comparison_id}/{arm_id}/{row['delivery_id']}")
    return AbTestRow(
        comparison_id=record.text("comparison_id"),  # type: ignore[arg-type]
        arm_id=record.text("arm_id"),  # type: ignore[arg-type]
        delivery_id=record.text("delivery_id"),  # type: ignore[arg-type]
        assignment_method=record.text("assignment_method"),  # type: ignore[arg-type]
        changed_element=record.text("changed_element"),  # type: ignore[arg-type]
        held_fixed=record.text("held_fixed"),  # type: ignore[arg-type]
        reported_on=record.date("reported_on"),  # type: ignore[arg-type]
    )


def _convert_segment(row: sqlite3.Row, source: str) -> VideoSegment:
    record = _Row(row, source, str(row["segment_report_id"]))
    return VideoSegment(
        segment_report_id=record.text("segment_report_id"),  # type: ignore[arg-type]
        delivery_id=record.text("delivery_id"),  # type: ignore[arg-type]
        segment_start_ms=record.integer("segment_start_ms"),  # type: ignore[arg-type]
        segment_end_ms=record.integer("segment_end_ms"),  # type: ignore[arg-type]
        playbacks_at_start=record.integer("playbacks_at_start"),  # type: ignore[arg-type]
        playbacks_at_end=record.integer("playbacks_at_end"),  # type: ignore[arg-type]
        cta_clicks=record.integer("cta_clicks", nullable=True),
        reported_on=record.date("reported_on"),  # type: ignore[arg-type]
    )


def _convert_ad_limit(row: sqlite3.Row, source: str) -> AdLimit:
    record = _Row(row, source, str(row["limit_id"]))
    return AdLimit(
        limit_id=record.text("limit_id"),  # type: ignore[arg-type]
        scope_id=record.text("scope_id"),  # type: ignore[arg-type]
        ad_id=record.text("ad_id"),  # type: ignore[arg-type]
        max_spend_usd=record.money("max_spend_usd", nullable=True, minimum=Decimal("0")),
        remaining_capacity=record.integer("remaining_capacity", nullable=True),
        effective_on=record.date("effective_on"),  # type: ignore[arg-type]
        reported_on=record.date("reported_on"),  # type: ignore[arg-type]
        reason=record.text("reason"),  # type: ignore[arg-type]
    )


def _load_table(
    data_dir: Path,
    file_name: str,
    spec: TableSpec,
    converter: Callable[[sqlite3.Row, str], T],
) -> tuple[T, ...]:
    path = data_dir / file_name
    with Database(path, spec=spec) as database:
        return tuple(converter(row, file_name) for row in database.read_all())


class DatasetStore:
    """A fully loaded dataset: immutable records plus in-memory indexes."""

    def __init__(
        self,
        *,
        dataset_root: Path,
        requests: RequestRepository,
        sample_requests: RequestRepository | None,
        scopes: CaseScopeRepository,
        ads: AdRepository,
        deliveries: DeliveryRepository,
        outcomes: OutcomeRepository,
        secondary: SecondaryRepository,
        comparisons: AbTestRepository,
        video_segments: VideoSegmentRepository,
        ad_limits: AdLimitRepository,
        briefs: Mapping[str, CampaignBrief],
        media: MediaResolver,
    ) -> None:
        self.dataset_root = dataset_root
        self.requests = requests
        self.sample_requests = sample_requests
        self.scopes = scopes
        self.ads = ads
        self.deliveries = deliveries
        self.outcomes = outcomes
        self.secondary = secondary
        self.comparisons = comparisons
        self.video_segments = video_segments
        self.ad_limits = ad_limits
        self.briefs = dict(briefs)
        self.media = media
        self._integrity: IntegrityReport | None = None

    # ------------------------------------------------------------------
    # loading
    # ------------------------------------------------------------------

    @classmethod
    def load(cls, data_dir: str | Path) -> DatasetStore:
        """Load and validate every required input under ``data_dir``.

        Raises
        ------
        DatasetNotFoundError
            If the directory or a required file is missing.
        DataFormatError
            If a cell or CSV header cannot be parsed exactly.
        SchemaMismatchError
            If a database table, column, or declared type is not as expected.
        DuplicateRecordError
            If two rows claim the same primary key.
        DataIntegrityError
            If any ``error``-severity integrity finding was observed.
        """
        root = Path(data_dir).expanduser()
        if not root.is_dir():
            raise DatasetNotFoundError(root, "dataset directory does not exist")

        requests = RequestRepository(
            load_requests(root / REQUESTS_FILE), source=REQUESTS_FILE
        )

        sample_path = root / SAMPLE_REQUESTS_FILE
        sample_records = load_sample_requests(
            sample_path if sample_path.is_file() else None
        )
        sample_requests = (
            RequestRepository(sample_records, source=SAMPLE_REQUESTS_FILE)
            if sample_records is not None
            else None
        )

        scopes = CaseScopeRepository(
            _load_table(
                root, "case_scopes.sqlite", CASE_SCOPES_SPEC, _convert_case_scope
            ),
            source="case_scopes.sqlite",
        )
        ads = AdRepository(
            _load_table(root, "ads.sqlite", ADS_SPEC, _convert_ad),
            source="ads.sqlite",
        )
        deliveries = DeliveryRepository(
            _load_table(
                root, "delivery_report.sqlite", DELIVERY_SPEC, _convert_delivery
            ),
            source="delivery_report.sqlite",
        )
        outcomes = OutcomeRepository(
            _load_table(
                root, "outcome_reports.sqlite", OUTCOME_SPEC, _convert_outcome
            ),
            source="outcome_reports.sqlite",
        )
        secondary = SecondaryRepository(
            _load_table(
                root, "secondary_reports.sqlite", SECONDARY_SPEC, _convert_secondary
            ),
            source="secondary_reports.sqlite",
        )
        comparisons = AbTestRepository(
            rows=_load_table(root, "ab_tests.sqlite", AB_TESTS_SPEC, _convert_ab_row),
            source="ab_tests.sqlite",
        )
        video_segments = VideoSegmentRepository(
            _load_table(
                root,
                "video_segment_metrics.sqlite",
                VIDEO_SEGMENTS_SPEC,
                _convert_segment,
            ),
            source="video_segment_metrics.sqlite",
        )
        ad_limits = AdLimitRepository(
            _load_table(root, "ad_limits.sqlite", AD_LIMITS_SPEC, _convert_ad_limit),
            source="ad_limits.sqlite",
        )

        briefs = load_briefs(root / BRIEFS_DIR)
        media = MediaResolver(root)

        store = cls(
            dataset_root=root,
            requests=requests,
            sample_requests=sample_requests,
            scopes=scopes,
            ads=ads,
            deliveries=deliveries,
            outcomes=outcomes,
            secondary=secondary,
            comparisons=comparisons,
            video_segments=video_segments,
            ad_limits=ad_limits,
            briefs=briefs,
            media=media,
        )
        store._integrity = validate_dataset(store)
        store._integrity.raise_if_errors()
        return store

    # ------------------------------------------------------------------
    # diagnostics and access
    # ------------------------------------------------------------------

    @property
    def integrity(self) -> IntegrityReport:
        """Integrity findings and row counts from the load."""
        if self._integrity is None:
            raise DataLayerError("integrity report is only available after load()")
        return self._integrity

    def case_ids(self) -> tuple[str, ...]:
        """Scored case IDs, in request-file order."""
        return self.requests.all_ids()

    def sample_case_ids(self) -> tuple[str, ...]:
        """Sample case IDs, or ``()`` when the sample file is absent."""
        return self.sample_requests.all_ids() if self.sample_requests else ()

    def bundle(
        self,
        case_id: str,
        *,
        source: Literal["scored", "sample"] = "scored",
    ) -> CaseBundle:
        """Assemble the :class:`CaseBundle` for one case ID.

        ``source`` is explicit so a sample case can never be silently answered
        with the scored request that happens to share its ID range.
        """
        if source == "scored":
            request = self.requests.get(case_id)
        elif source == "sample":
            if self.sample_requests is None:
                raise DatasetNotFoundError(
                    self.dataset_root / SAMPLE_REQUESTS_FILE,
                    "no sample requests were loaded",
                )
            request = self.sample_requests.get(case_id)
        else:  # pragma: no cover - Literal narrowing, guarded for runtime callers
            raise DataLayerError(f"unknown request source {source!r}")
        return assemble_case(self, request)

    def media_paths(self, ad_id: str, *, must_exist: bool = False) -> tuple[Path, ...]:
        """Resolve every media path of one ad inside ``<dataset>/media``."""
        ad = self.ads.get(ad_id)
        return self.media.resolve_cell(ad.media_path, must_exist=must_exist)

    def __repr__(self) -> str:
        return (
            f"DatasetStore(root={str(self.dataset_root)!r}, "
            f"requests={len(self.requests)}, scopes={len(self.scopes)}, "
            f"ads={len(self.ads)}, deliveries={len(self.deliveries)})"
        )


def load_dataset(data_dir: str | Path) -> DatasetStore:
    """Convenience wrapper around :meth:`DatasetStore.load`."""
    return DatasetStore.load(data_dir)


__all__ = [
    "DatasetStore",
    "load_dataset",
    "AD_SOURCES",
    "REQUESTS_FILE",
    "SAMPLE_REQUESTS_FILE",
    "BRIEFS_DIR",
    "MEDIA_DIR",
]
