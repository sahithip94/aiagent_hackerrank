"""End-to-end tests for loading, integrity checks, and bundle assembly.

The fixture dataset is hand-written, not copied from the competition data. It is
small enough to reason about and includes one instance of every shape the real
data contains: a client scope, an eligible-but-zero-cap scope, an ineligible
scope, a peer scope, a client ad, a peer ad, a missing media file, a pending
outcome, an ad-limit history, a two-arm comparison, and a one-arm comparison.
"""

from __future__ import annotations

import csv
import os
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from orchestrate.data.errors import (
    DataIntegrityError,
    DatasetNotFoundError,
    RecordNotFoundError,
)
from orchestrate.data.store import DatasetStore

CASE_SCOPES_DDL = """
CREATE TABLE case_scopes (
    scope_id TEXT PRIMARY KEY NOT NULL,
    case_id TEXT,
    country TEXT NOT NULL,
    region TEXT,
    audience TEXT NOT NULL,
    platform TEXT NOT NULL,
    channel TEXT NOT NULL,
    device TEXT,
    os TEXT,
    language TEXT,
    age_band TEXT,
    eligible INTEGER,
    max_spend_usd REAL
)
"""

ADS_DDL = """
CREATE TABLE ads (
    ad_id TEXT PRIMARY KEY NOT NULL,
    campaign_id TEXT NOT NULL,
    ad_copy TEXT,
    cta TEXT,
    media_path TEXT NOT NULL,
    ad_source TEXT NOT NULL,
    brand TEXT NOT NULL
)
"""

DELIVERY_DDL = """
CREATE TABLE delivery_report (
    delivery_id TEXT PRIMARY KEY NOT NULL,
    scope_id TEXT NOT NULL,
    delivery_date TEXT NOT NULL,
    impressions INTEGER NOT NULL,
    clicks INTEGER NOT NULL,
    interactions INTEGER,
    video_starts INTEGER,
    spend_usd REAL NOT NULL,
    ad_id TEXT NOT NULL
)
"""

OUTCOME_DDL = """
CREATE TABLE outcome_reports (
    report_id TEXT PRIMARY KEY NOT NULL,
    delivery_id TEXT NOT NULL,
    event TEXT NOT NULL,
    stage TEXT NOT NULL,
    count INTEGER,
    reported_on TEXT NOT NULL,
    settles_on TEXT,
    measurement_definition TEXT
)
"""

SECONDARY_DDL = """
CREATE TABLE secondary_reports (
    report_id TEXT PRIMARY KEY NOT NULL,
    delivery_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    numerator INTEGER,
    denominator INTEGER NOT NULL,
    window_days INTEGER NOT NULL,
    reported_on TEXT NOT NULL,
    settles_on TEXT
)
"""

AB_TESTS_DDL = """
CREATE TABLE ab_tests (
    comparison_id TEXT NOT NULL,
    arm_id TEXT NOT NULL,
    delivery_id TEXT NOT NULL,
    assignment_method TEXT NOT NULL,
    changed_element TEXT NOT NULL,
    held_fixed TEXT NOT NULL,
    reported_on TEXT NOT NULL,
    PRIMARY KEY (comparison_id, arm_id, delivery_id)
)
"""

VIDEO_SEGMENTS_DDL = """
CREATE TABLE video_segment_metrics (
    segment_report_id TEXT PRIMARY KEY NOT NULL,
    delivery_id TEXT NOT NULL,
    segment_start_ms INTEGER NOT NULL,
    segment_end_ms INTEGER NOT NULL,
    playbacks_at_start INTEGER NOT NULL,
    playbacks_at_end INTEGER NOT NULL,
    cta_clicks INTEGER,
    reported_on TEXT NOT NULL
)
"""

AD_LIMITS_DDL = """
CREATE TABLE ad_limits (
    limit_id TEXT PRIMARY KEY NOT NULL,
    scope_id TEXT NOT NULL,
    ad_id TEXT NOT NULL,
    max_spend_usd REAL,
    remaining_capacity INTEGER,
    effective_on TEXT NOT NULL,
    reported_on TEXT NOT NULL,
    reason TEXT NOT NULL
)
"""

REQUEST_COLUMNS = (
    "case_id",
    "campaign_id",
    "question",
    "as_of",
    "decision_deadline",
    "budget_usd",
    "objective",
    "success_event",
    "outcome_value_usd",
    "incentive_cost_usd",
    "secondary_metric",
    "secondary_operator",
    "secondary_limit_pct",
)

BRIEF_TEMPLATE = """# {brand} · Test brief

- **Campaign ID** `{campaign_id}`

## What the campaign is about

{brand} wants more first orders.

## Success criteria

- **Primary metric** Cost per first order.
- **Qualifying outcome** One first paid order within 48 hours.

## Budget

- **Total budget** USD {budget}.
- **Testing allowance** Up to USD {allowance} of the total.
- **Decision deadline** Within 48 hours of the reporting cutoff.
"""


def _write_database(
    path: Path,
    ddl: str,
    insert: str,
    rows: tuple[tuple[object, ...], ...],
) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(ddl)
        connection.executemany(insert, rows)
        connection.commit()
    finally:
        connection.close()


def _write_requests(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(REQUEST_COLUMNS))
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _request_row(case_id: str, campaign_id: str, budget: str) -> dict[str, str]:
    return {
        "case_id": case_id,
        "campaign_id": campaign_id,
        "question": "Where should the next dollar go?",
        "as_of": "2026-01-15",
        "decision_deadline": "2026-01-17",
        "budget_usd": budget,
        "objective": "cost_per_outcome",
        "success_event": "first_order",
        "outcome_value_usd": "26.0",
        "incentive_cost_usd": "",
        "secondary_metric": "seven_day_uninstall_rate",
        "secondary_operator": "<=",
        "secondary_limit_pct": "10",
    }


def build_dataset(root: Path, *, corrupt: str | None = None) -> Path:
    """Create a miniature dataset covering every supported record shape."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "media" / "acme").mkdir(parents=True, exist_ok=True)
    (root / "media" / "acme" / "one.jpg").write_bytes(b"jpg")
    (root / "campaign_briefs").mkdir(parents=True, exist_ok=True)

    (root / "campaign_briefs" / "acme.md").write_text(
        BRIEF_TEMPLATE.format(
            brand="Acme", campaign_id="campaign_01", budget="1,200", allowance="580"
        ),
        encoding="utf-8",
    )
    (root / "campaign_briefs" / "beta.md").write_text(
        BRIEF_TEMPLATE.format(
            brand="Beta", campaign_id="campaign_02", budget="800", allowance="300"
        ),
        encoding="utf-8",
    )

    _write_requests(
        root / "marketing_requests.csv",
        [_request_row("case_01", "campaign_01", "171"), _request_row("case_02", "campaign_02", "0")],
    )
    _write_requests(
        root / "sample_marketing_requests.csv",
        [_request_row("case_90", "campaign_01", "150")],
    )
    # The output templates are not inputs and must never block loading.
    (root / "sample_output.csv").write_text("not,a,valid,template\n", encoding="utf-8")
    (root / "output.csv").write_text("junk\n", encoding="utf-8")

    _write_database(
        root / "case_scopes.sqlite",
        CASE_SCOPES_DDL,
        "INSERT INTO case_scopes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ("scope_01", "case_01", "US", "Seattle", "new customers", "Facebook", "facebook_feed", None, None, None, None, 1, 100.0),
            ("scope_02", "case_01", "US", "Seattle", "new customers", "Instagram", "instagram_feed", None, None, None, None, 1, 0.0),
            ("scope_03", "case_02", "US", "Austin", "existing customers", "Facebook", "facebook_feed", None, None, None, None, 0, None),
            ("scope_09", None, "US", "Boston", "peer audience", "Facebook", "facebook_feed", None, None, None, None, None, None),
        ),
    )

    media = "../escape.jpg" if corrupt == "unsafe_media" else "media/acme/missing.jpg"
    _write_database(
        root / "ads.sqlite",
        ADS_DDL,
        "INSERT INTO ads VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            ("ad_01", "campaign_01", "copy", "Order now", "media/acme/one.jpg", "campaign", "Acme"),
            ("ad_02", "campaign_01", None, None, "", "peer", "Rival"),
            ("ad_03", "campaign_02", "copy", "Book now", media, "campaign", "Beta"),
        ),
    )

    deliveries = [
        ("delivery_01", "scope_01", "2026-01-10", 1000, 50, 60, None, 40.5, "ad_01"),
        ("delivery_02", "scope_09", "2026-01-11", 2000, 100, 140, 500, 80.25, "ad_02"),
        ("delivery_03", "scope_03", "2026-01-12", 500, 10, 12, None, 12.0, "ad_03"),
    ]
    if corrupt == "delivery_scope":
        deliveries.append(
            ("delivery_04", "scope_999", "2026-01-12", 100, 1, 1, None, 1.0, "ad_01")
        )
    _write_database(
        root / "delivery_report.sqlite",
        DELIVERY_DDL,
        "INSERT INTO delivery_report VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        tuple(deliveries),
    )

    _write_database(
        root / "outcome_reports.sqlite",
        OUTCOME_DDL,
        "INSERT INTO outcome_reports VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ("report_01", "delivery_01", "first_order", "outcome", 5, "2026-01-12", None, "Signed review."),
            ("report_02", "delivery_01", "first_order", "outcome", None, "2026-01-13", "2026-01-20", "Pending."),
            ("report_03", "delivery_02", "peer_order", "outcome", 3, "2026-01-14", None, None),
        ),
    )

    _write_database(
        root / "secondary_reports.sqlite",
        SECONDARY_DDL,
        "INSERT INTO secondary_reports VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ("sec_01", "delivery_01", "seven_day_uninstall_rate", 2, 25, 7, "2026-01-12", None),
        ),
    )

    _write_database(
        root / "ab_tests.sqlite",
        AB_TESTS_DDL,
        "INSERT INTO ab_tests VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            ("ab-test_01", "arm_01", "delivery_01", "randomized", "opening scene", "audience, placement", "2026-01-10"),
            ("ab-test_01", "arm_02", "delivery_02", "randomized", "opening scene", "audience, placement", "2026-01-10"),
            ("ab-test_02", "arm_01", "delivery_03", "randomized", "caption", "audience", "2026-01-12"),
        ),
    )

    _write_database(
        root / "video_segment_metrics.sqlite",
        VIDEO_SEGMENTS_DDL,
        "INSERT INTO video_segment_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (("seg_01", "delivery_02", 0, 5000, 100, 80, 2, "2026-01-12"),),
    )

    _write_database(
        root / "ad_limits.sqlite",
        AD_LIMITS_DDL,
        "INSERT INTO ad_limits VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ("limit_01", "scope_01", "ad_01", 55.0, 10, "2026-01-05", "2026-01-05", "ops approval"),
            ("limit_02", "scope_01", "ad_01", 40.0, None, "2026-01-20", "2026-01-10", "later approval"),
            ("limit_03", "scope_09", "ad_02", 25.0, 0, "2026-01-06", "2026-01-06", "peer cap"),
        ),
    )
    return root


@pytest.fixture()
def dataset(tmp_path: Path) -> Path:
    return build_dataset(tmp_path / "dataset")


# --------------------------------------------------------------------------
# happy path
# --------------------------------------------------------------------------


def test_loads_every_table_and_reports_counts(dataset: Path) -> None:
    store = DatasetStore.load(dataset)
    report = store.integrity

    assert not report.has_errors()
    assert report.stat("requests") == 2
    assert report.stat("sample_requests") == 1
    assert report.stat("scopes") == 4
    assert report.stat("scopes_peer") == 1
    assert report.stat("ads") == 3
    assert report.stat("deliveries") == 3
    assert report.stat("outcome_reports") == 3
    assert report.stat("secondary_reports") == 1
    assert report.stat("comparisons") == 2
    assert report.stat("ab_test_rows") == 3
    assert report.stat("video_segments") == 1
    assert report.stat("ad_limits") == 3
    assert report.stat("briefs") == 2


def test_money_is_always_decimal(dataset: Path) -> None:
    store = DatasetStore.load(dataset)

    request = store.requests.get("case_01")
    scope = store.scopes.get("scope_01")
    delivery = store.deliveries.get("delivery_01")
    limit = store.ad_limits.get("limit_01")
    brief = store.briefs["campaign_01"]

    for value in (
        request.budget_usd,
        scope.max_spend_usd,
        delivery.spend_usd,
        limit.max_spend_usd,
        brief.total_budget_usd,
        brief.testing_allowance_usd,
    ):
        assert isinstance(value, Decimal)


def test_expected_warnings_are_recorded_not_raised(dataset: Path) -> None:
    store = DatasetStore.load(dataset)
    checks = {finding.check for finding in store.integrity.warnings}

    assert "media_file_missing" in checks
    assert "ad_limit_effective_after_report" in checks
    assert "comparison_fewer_than_two_arms" in checks


def test_zero_cap_is_info_not_error(dataset: Path) -> None:
    store = DatasetStore.load(dataset)
    checks = {finding.check for finding in store.integrity.infos}
    assert "eligible_scope_zero_cap" in checks


def test_optional_output_templates_are_not_read(dataset: Path) -> None:
    # build_dataset writes junk into sample_output.csv and output.csv.
    store = DatasetStore.load(dataset)
    assert len(store.requests) == 2


def test_sample_file_is_optional(tmp_path: Path) -> None:
    root = build_dataset(tmp_path / "dataset")
    (root / "sample_marketing_requests.csv").unlink()

    store = DatasetStore.load(root)
    assert store.sample_requests is None
    assert store.sample_case_ids() == ()
    assert store.integrity.stat("sample_requests") == 0


# --------------------------------------------------------------------------
# bundle assembly
# --------------------------------------------------------------------------


def test_bundle_gathers_case_scope_records(dataset: Path) -> None:
    store = DatasetStore.load(dataset)
    bundle = store.bundle("case_01")

    assert bundle.request.case_id == "case_01"
    assert bundle.brief.campaign_id == "campaign_01"
    assert [scope.scope_id for scope in bundle.scopes] == ["scope_01", "scope_02"]
    assert [scope.scope_id for scope in bundle.peer_scopes] == ["scope_09"]
    assert [ad.ad_id for ad in bundle.ads] == ["ad_01", "ad_02"]
    assert [ad.ad_id for ad in bundle.client_ads] == ["ad_01"]
    assert [ad.ad_id for ad in bundle.peer_ads] == ["ad_02"]
    assert [d.delivery_id for d in bundle.client_deliveries] == ["delivery_01"]
    assert [d.delivery_id for d in bundle.peer_deliveries] == ["delivery_02"]
    assert [d.delivery_id for d in bundle.deliveries] == [
        "delivery_01",
        "delivery_02",
    ]
    assert [r.report_id for r in bundle.outcome_reports] == [
        "report_01",
        "report_02",
        "report_03",
    ]
    assert [r.report_id for r in bundle.secondary_reports] == ["sec_01"]
    assert [g.comparison_id for g in bundle.comparisons] == ["ab-test_01"]
    assert [s.segment_report_id for s in bundle.video_segments] == ["seg_01"]
    assert [limit.limit_id for limit in bundle.ad_limits] == [
        "limit_01",
        "limit_02",
        "limit_03",
    ]


def test_bundle_preserves_pending_reports_and_arm_rows(dataset: Path) -> None:
    store = DatasetStore.load(dataset)
    bundle = store.bundle("case_01")

    pending = [report for report in bundle.outcome_reports if report.count is None]
    assert len(pending) == 1
    assert pending[0].settles_on == date(2026, 1, 20)

    comparison = bundle.comparisons[0]
    assert comparison.row_count == 2
    assert comparison.distinct_arm_count == 2
    assert comparison.arm_ids == ("arm_01", "arm_02")


def test_bundle_for_case_without_peer_creatives(dataset: Path) -> None:
    store = DatasetStore.load(dataset)
    bundle = store.bundle("case_02")

    assert [scope.scope_id for scope in bundle.scopes] == ["scope_03"]
    assert bundle.peer_scopes == ()
    assert [ad.ad_id for ad in bundle.ads] == ["ad_03"]
    assert [d.delivery_id for d in bundle.deliveries] == ["delivery_03"]
    assert [g.comparison_id for g in bundle.comparisons] == ["ab-test_02"]
    assert bundle.outcome_reports == ()
    assert bundle.ad_limits == ()


def test_sample_bundle_requires_explicit_source(dataset: Path) -> None:
    store = DatasetStore.load(dataset)

    sample = store.bundle("case_90", source="sample")
    assert sample.request.case_id == "case_90"

    with pytest.raises(RecordNotFoundError):
        store.bundle("case_90")


def test_unknown_case_raises(dataset: Path) -> None:
    store = DatasetStore.load(dataset)
    with pytest.raises(RecordNotFoundError):
        store.bundle("case_404")


def test_media_paths_are_resolved_by_ad_id(dataset: Path) -> None:
    store = DatasetStore.load(dataset)

    (path,) = store.media_paths("ad_01", must_exist=True)
    assert path.is_file()

    with pytest.raises(RecordNotFoundError):
        store.media_paths("ad_03", must_exist=True)

    assert store.media_paths("ad_02") == ()


# --------------------------------------------------------------------------
# failure paths
# --------------------------------------------------------------------------


def test_missing_dataset_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(DatasetNotFoundError):
        DatasetStore.load(tmp_path / "absent")


def test_missing_required_requests_csv_raises(tmp_path: Path) -> None:
    root = build_dataset(tmp_path / "dataset")
    (root / "marketing_requests.csv").unlink()
    with pytest.raises(DatasetNotFoundError):
        DatasetStore.load(root)


def test_broken_delivery_link_raises_aggregate_integrity_error(tmp_path: Path) -> None:
    root = build_dataset(tmp_path / "dataset", corrupt="delivery_scope")
    with pytest.raises(DataIntegrityError) as excinfo:
        DatasetStore.load(root)

    report = excinfo.value.report
    assert [finding.check for finding in report.errors] == ["delivery_scope_missing"]
    assert "delivery_04" in report.errors[0].source_ids


def test_unsafe_media_path_is_an_integrity_error(tmp_path: Path) -> None:
    root = build_dataset(tmp_path / "dataset", corrupt="unsafe_media")
    with pytest.raises(DataIntegrityError) as excinfo:
        DatasetStore.load(root)

    checks = [finding.check for finding in excinfo.value.report.errors]
    assert checks == ["media_path_unsafe"]


def test_schema_mismatch_still_names_the_column(tmp_path: Path) -> None:
    root = build_dataset(tmp_path / "dataset")
    connection = sqlite3.connect(root / "ads.sqlite")
    connection.execute("ALTER TABLE ads ADD COLUMN surprise TEXT")
    connection.commit()
    connection.close()

    with pytest.raises(Exception) as excinfo:
        DatasetStore.load(root)
    message = str(excinfo.value)
    assert "ads.sqlite" in message
    assert "ads" in message
    assert "surprise" in message


# --------------------------------------------------------------------------
# the real scored dataset, when present
# --------------------------------------------------------------------------

OFFICIAL_DATASET = Path(
    r"C:\Users\Lenovo\OneDrive\Desktop\hackerrank-orchestrate-december26\dataset"
)


def _official_dataset() -> Path:
    configured = os.environ.get("ORCHESTRATE_DATA_DIR")
    return Path(configured) if configured else OFFICIAL_DATASET


@pytest.mark.skipif(
    not _official_dataset().is_dir(), reason="official dataset is not available"
)
def test_official_dataset_loads_with_expected_counts() -> None:
    store = DatasetStore.load(_official_dataset())
    report = store.integrity

    assert not report.has_errors()
    assert report.stat("requests") == 500
    assert report.stat("sample_requests") == 37
    assert report.stat("scopes") == 1239
    assert report.stat("scopes_peer") == 45
    assert report.stat("ads") == 221
    assert report.stat("deliveries") == 2155
    assert report.stat("outcome_reports") == 4571
    assert report.stat("secondary_reports") == 2193
    assert report.stat("comparisons") == 98
    assert report.stat("ab_test_rows") == 210
    assert report.stat("video_segments") == 594
    assert report.stat("ad_limits") == 792
    assert report.stat("briefs") == 30

    bundle = store.bundle("case_36")
    assert bundle.request.campaign_id == "campaign_02"
    assert all(isinstance(scope.max_spend_usd, Decimal) for scope in bundle.scopes if scope.max_spend_usd is not None)
