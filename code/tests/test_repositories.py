"""Tests for the in-memory repositories.

Each repository is built from hand-written records so the assertions describe
the lookup contract, not the competition dataset. The last group covers the
two tables where a naive implementation loses rows: ad-limit history and
three-row A/B comparisons.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest

from orchestrate.data.errors import DuplicateRecordError, RecordNotFoundError
from orchestrate.data.indexes import IndexedTable, group_by, sorted_group_by
from orchestrate.data.models import (
    AbTestRow,
    Ad,
    AdLimit,
    CaseScope,
    Delivery,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
    VideoSegment,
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


@dataclass(frozen=True)
class Widget:
    widget_id: str
    group: str | None
    rank: int


def widgets() -> tuple[Widget, ...]:
    return (
        Widget("w1", "a", 2),
        Widget("w2", None, 1),
        Widget("w3", "a", 1),
        Widget("w4", "b", 1),
    )


# --------------------------------------------------------------------------
# index helpers
# --------------------------------------------------------------------------


def test_indexed_table_get_find_and_all() -> None:
    table = IndexedTable(kind="widget", pk_field="widget_id", records=widgets())
    assert table.get("w2").group is None
    assert table.find("w3") == Widget("w3", "a", 1)
    assert table.find("absent") is None
    assert len(table) == 4
    assert "w1" in table
    assert [record.widget_id for record in table] == ["w1", "w2", "w3", "w4"]
    assert table.all()[0].widget_id == "w1"


def test_indexed_table_rejects_duplicate_primary_key() -> None:
    rows = (Widget("w1", "a", 1), Widget("w1", "b", 2))
    with pytest.raises(DuplicateRecordError) as excinfo:
        IndexedTable(
            kind="widget",
            pk_field="widget_id",
            records=rows,
            source="widgets.sqlite",
        )
    assert excinfo.value.record_id == "w1"
    assert excinfo.value.count == 2
    assert excinfo.value.source == "widgets.sqlite"


def test_indexed_table_missing_id_raises() -> None:
    table = IndexedTable(kind="widget", pk_field="widget_id", records=widgets())
    with pytest.raises(RecordNotFoundError) as excinfo:
        table.get("nope")
    assert excinfo.value.kind == "widget"
    assert excinfo.value.record_id == "nope"


def test_group_by_preserves_order_and_none_group() -> None:
    groups = group_by(widgets(), key=lambda widget: widget.group)
    assert list(groups) == ["a", None, "b"]
    assert [record.widget_id for record in groups["a"]] == ["w1", "w3"]
    assert [record.widget_id for record in groups[None]] == ["w2"]


def test_sorted_group_by_sorts_inside_each_group() -> None:
    groups = sorted_group_by(
        widgets(),
        key=lambda widget: widget.group,
        sort_key=lambda widget: widget.rank,
    )
    assert [record.widget_id for record in groups["a"]] == ["w3", "w1"]


# --------------------------------------------------------------------------
# record factories
# --------------------------------------------------------------------------


def request(case_id: str, campaign_id: str = "campaign_01") -> MarketingRequest:
    return MarketingRequest(
        case_id=case_id,
        campaign_id=campaign_id,
        question="question",
        as_of=date(2026, 1, 13),
        decision_deadline=date(2026, 1, 15),
        budget_usd=Decimal("150"),
        objective="cost_per_outcome",
        success_event="first_order",
        outcome_value_usd=None,
        incentive_cost_usd=None,
        secondary_metric="uninstall_rate",
        secondary_operator="<=",
        secondary_limit_pct=10,
    )


def scope(
    scope_id: str, case_id: str | None, *, eligible: bool | None = True
) -> CaseScope:
    return CaseScope(
        scope_id=scope_id,
        case_id=case_id,
        country="US",
        region="Seattle",
        audience="new customers",
        platform="Facebook",
        channel="facebook_feed",
        device=None,
        os=None,
        language=None,
        age_band=None,
        eligible=eligible,
        max_spend_usd=Decimal("100"),
    )


def ad(ad_id: str, campaign_id: str = "campaign_01", source: str = "campaign") -> Ad:
    return Ad(
        ad_id=ad_id,
        campaign_id=campaign_id,
        ad_copy="copy",
        cta="Order now",
        media_path="",
        ad_source=source,
        brand="Acme",
    )


def delivery(
    delivery_id: str,
    scope_id: str,
    *,
    ad_id: str = "ad_01",
    delivered_on: date = date(2026, 1, 10),
) -> Delivery:
    return Delivery(
        delivery_id=delivery_id,
        scope_id=scope_id,
        delivery_date=delivered_on,
        impressions=1000,
        clicks=50,
        interactions=60,
        video_starts=None,
        spend_usd=Decimal("40"),
        ad_id=ad_id,
    )


def outcome(
    report_id: str, delivery_id: str, reported_on: date, *, count: int | None = 5
) -> OutcomeReport:
    return OutcomeReport(
        report_id=report_id,
        delivery_id=delivery_id,
        event="first_order",
        stage="outcome",
        count=count,
        reported_on=reported_on,
        settles_on=None if count is not None else reported_on,
        measurement_definition=None,
    )


def secondary(
    report_id: str, delivery_id: str, reported_on: date
) -> SecondaryReport:
    return SecondaryReport(
        report_id=report_id,
        delivery_id=delivery_id,
        metric="uninstall_rate",
        numerator=2,
        denominator=25,
        window_days=7,
        reported_on=reported_on,
        settles_on=None,
    )


def segment(segment_report_id: str, delivery_id: str, start_ms: int) -> VideoSegment:
    return VideoSegment(
        segment_report_id=segment_report_id,
        delivery_id=delivery_id,
        segment_start_ms=start_ms,
        segment_end_ms=start_ms + 1000,
        playbacks_at_start=100,
        playbacks_at_end=80,
        cta_clicks=2,
        reported_on=date(2026, 1, 10),
    )


def limit(
    limit_id: str,
    scope_id: str,
    ad_id: str,
    effective_on: date,
    reported_on: date,
) -> AdLimit:
    return AdLimit(
        limit_id=limit_id,
        scope_id=scope_id,
        ad_id=ad_id,
        max_spend_usd=Decimal("55"),
        remaining_capacity=None,
        effective_on=effective_on,
        reported_on=reported_on,
        reason="operations approval",
    )


def ab_row(comparison_id: str, arm_id: str, delivery_id: str) -> AbTestRow:
    return AbTestRow(
        comparison_id=comparison_id,
        arm_id=arm_id,
        delivery_id=delivery_id,
        assignment_method="randomized",
        changed_element="opening scene",
        held_fixed="audience, placement, offer",
        reported_on=date(2026, 1, 10),
    )


# --------------------------------------------------------------------------
# simple repositories
# --------------------------------------------------------------------------


def test_request_repository_by_campaign_and_missing_case() -> None:
    repo = RequestRepository(
        (request("case_01"), request("case_02"), request("case_03", "campaign_02")),
        source="requests.csv",
    )
    assert [r.case_id for r in repo.for_campaign("campaign_01")] == [
        "case_01",
        "case_02",
    ]
    assert repo.for_campaign("absent") == ()
    assert repo.get("case_03").campaign_id == "campaign_02"
    assert "case_03" in repo
    assert "case_99" not in repo
    with pytest.raises(RecordNotFoundError):
        repo.get("case_99")


def test_case_scopes_keep_peer_group_separate() -> None:
    repo = CaseScopeRepository(
        (
            scope("scope_01", "case_01"),
            scope("scope_02", "case_01", eligible=False),
            scope("scope_09", None, eligible=None),
        ),
        source="case_scopes.sqlite",
    )
    assert [s.scope_id for s in repo.for_case("case_01")] == ["scope_01", "scope_02"]
    assert [s.scope_id for s in repo.for_case("absent")] == []
    assert [s.scope_id for s in repo.peer_scopes()] == ["scope_09"]
    assert repo.get("scope_02").eligible is False
    assert repo.get("scope_09").eligible is None


def test_ads_grouped_by_campaign_including_peer() -> None:
    repo = AdRepository(
        (
            ad("ad_01"),
            ad("ad_09", source="peer"),
            ad("ad_03", campaign_id="campaign_02"),
        ),
        source="ads.sqlite",
    )
    assert [a.ad_id for a in repo.for_campaign("campaign_01")] == ["ad_01", "ad_09"]
    assert repo.get("ad_09").ad_source == "peer"


def test_deliveries_grouped_by_scope() -> None:
    repo = DeliveryRepository(
        (
            delivery("delivery_01", "scope_01"),
            delivery("delivery_02", "scope_01", ad_id="ad_02"),
            delivery("delivery_03", "scope_02"),
        ),
        source="delivery_report.sqlite",
    )
    assert [d.delivery_id for d in repo.for_scope("scope_01")] == [
        "delivery_01",
        "delivery_02",
    ]
    assert repo.for_scope("absent") == ()


def test_outcome_reports_are_chronological_and_complete() -> None:
    later = date(2026, 2, 1)
    earlier = date(2026, 1, 20)
    repo = OutcomeRepository(
        (
            outcome("report_02", "delivery_01", later),
            outcome("report_01", "delivery_01", earlier),
            outcome("report_03", "delivery_01", later, count=None),
        ),
        source="outcome_reports.sqlite",
    )
    reports = repo.for_delivery("delivery_01")
    assert [r.report_id for r in reports] == ["report_01", "report_02", "report_03"]
    assert reports[2].count is None


def test_secondary_reports_grouped_by_delivery() -> None:
    repo = SecondaryRepository(
        (
            secondary("s2", "delivery_01", date(2026, 2, 1)),
            secondary("s1", "delivery_01", date(2026, 1, 20)),
        ),
        source="secondary_reports.sqlite",
    )
    assert [r.report_id for r in repo.for_delivery("delivery_01")] == ["s1", "s2"]
    assert repo.for_delivery("delivery_99") == ()


def test_video_segments_are_sorted_by_start_time() -> None:
    repo = VideoSegmentRepository(
        (
            segment("seg_b", "delivery_01", 30_000),
            segment("seg_a", "delivery_01", 0),
            segment("seg_c", "delivery_02", 0),
        ),
        source="video_segment_metrics.sqlite",
    )
    assert [s.segment_report_id for s in repo.for_delivery("delivery_01")] == [
        "seg_a",
        "seg_b",
    ]
    assert repo.for_delivery("delivery_02")[0].segment_report_id == "seg_c"


# --------------------------------------------------------------------------
# history that must not be collapsed
# --------------------------------------------------------------------------


def test_ad_limits_preserve_every_record_for_a_pair() -> None:
    repo = AdLimitRepository(
        (
            limit("ad-limit_3", "scope_01", "ad_01", date(2026, 7, 19), date(2026, 7, 15)),
            limit("ad-limit_1", "scope_01", "ad_01", date(2026, 7, 9), date(2026, 7, 9)),
            limit("ad-limit_2", "scope_01", "ad_01", date(2026, 7, 14), date(2026, 7, 14)),
            limit("ad-limit_4", "scope_01", "ad_02", date(2026, 7, 9), date(2026, 7, 9)),
            limit("ad-limit_5", "scope_02", "ad_01", date(2026, 7, 9), date(2026, 7, 9)),
        ),
        source="ad_limits.sqlite",
    )
    history = repo.for_pair("scope_01", "ad_01")
    assert [row.limit_id for row in history] == [
        "ad-limit_1",
        "ad-limit_2",
        "ad-limit_3",
    ]
    assert [row.effective_on for row in history] == [
        date(2026, 7, 9),
        date(2026, 7, 14),
        date(2026, 7, 19),
    ]
    assert repo.for_pair("scope_01", "ad_99") == ()
    assert [row.limit_id for row in repo.for_scope("scope_01")] == [
        "ad-limit_1",
        "ad-limit_4",
        "ad-limit_2",
        "ad-limit_3",
    ]


def test_ab_tests_keep_three_row_two_arm_shape() -> None:
    repo = AbTestRepository(
        rows=(
            ab_row("ab-test_01", "arm_01", "delivery_01"),
            ab_row("ab-test_01", "arm_02", "delivery_02"),
            ab_row("ab-test_02", "arm_01", "delivery_03"),
            ab_row("ab-test_02", "arm_02", "delivery_04"),
            ab_row("ab-test_02", "arm_02", "delivery_05"),
            ab_row("ab-test_03", "arm_01", "delivery_06"),
        ),
        source="ab_tests.sqlite",
    )
    assert len(repo) == 3
    assert repo.get("ab-test_01").row_count == 2
    three = repo.get("ab-test_02")
    assert three.row_count == 3
    assert three.distinct_arm_count == 2
    assert three.arm_ids == ("arm_01", "arm_02")
    assert three.delivery_ids == ("delivery_03", "delivery_04", "delivery_05")
    assert repo.get("ab-test_03").distinct_arm_count == 1
    assert {g.comparison_id for g in repo.for_delivery("delivery_05")} == {
        "ab-test_02"
    }
    assert repo.for_delivery("delivery_99") == ()
    assert len(repo.rows()) == 6
    with pytest.raises(RecordNotFoundError):
        repo.get("ab-test_99")


def test_ab_test_duplicate_composite_key_is_rejected() -> None:
    row = ab_row("ab-test_01", "arm_01", "delivery_01")
    with pytest.raises(DuplicateRecordError):
        AbTestRepository(rows=(row, row), source="ab_tests.sqlite")
