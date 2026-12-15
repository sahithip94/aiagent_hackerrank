"""Unit tests for snapshot selection, quality screening and A/B qualification."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from orchestrate.data.models import (
    AbTestRow,
    ComparisonArm,
    ComparisonGroup,
    Delivery,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
)
from orchestrate.metrics.evidence import (
    comparison_evidence,
    outcome_evidence,
    quality_exclusion,
    secondary_evidence,
)
from orchestrate.metrics.models import (
    AFTER_CUTOFF,
    EXCLUDED_QUALITY,
    NOT_OWNED,
    PENDING,
    SELECTED,
    SUPERSEDED,
    USABLE,
)


def outcome(
    report_id: str,
    *,
    count: int | None,
    reported_on: str,
    delivery_id: str = "delivery_1",
    event: str = "success",
    stage: str = "outcome",
    settles_on: str | None = None,
    definition: str | None = None,
) -> OutcomeReport:
    return OutcomeReport(
        report_id=report_id,
        delivery_id=delivery_id,
        event=event,
        stage=stage,
        count=count,
        reported_on=date.fromisoformat(reported_on),
        settles_on=date.fromisoformat(settles_on) if settles_on else None,
        measurement_definition=definition,
    )


def secondary(
    report_id: str,
    *,
    numerator: int | None,
    denominator: int,
    reported_on: str,
    delivery_id: str = "delivery_1",
    metric: str = "rate",
    window_days: int = 7,
    settles_on: str | None = None,
) -> SecondaryReport:
    return SecondaryReport(
        report_id=report_id,
        delivery_id=delivery_id,
        metric=metric,
        numerator=numerator,
        denominator=denominator,
        window_days=window_days,
        reported_on=date.fromisoformat(reported_on),
        settles_on=date.fromisoformat(settles_on) if settles_on else None,
    )


def delivery(
    delivery_id: str = "delivery_1",
    *,
    ad_id: str = "ad_1",
    scope_id: str = "scope_1",
    spend: str = "10",
) -> Delivery:
    return Delivery(
        delivery_id=delivery_id,
        scope_id=scope_id,
        delivery_date=date(2026, 1, 1),
        impressions=100,
        clicks=10,
        interactions=None,
        video_starts=None,
        spend_usd=Decimal(spend),
        ad_id=ad_id,
    )


def request(
    *,
    as_of: str = "2026-01-10",
    success_event: str = "success",
    secondary_metric: str = "rate",
) -> MarketingRequest:
    return MarketingRequest(
        case_id="case_x",
        campaign_id="campaign_x",
        question="",
        as_of=date.fromisoformat(as_of),
        decision_deadline=date(2026, 1, 12),
        budget_usd=Decimal("100"),
        objective="cost_per_outcome",
        success_event=success_event,
        outcome_value_usd=None,
        incentive_cost_usd=None,
        secondary_metric=secondary_metric,
        secondary_operator="<=",
        secondary_limit_pct=10,
    )


def test_latest_visible_snapshot_wins_and_older_is_audited():
    rows = [
        outcome("r1", count=5, reported_on="2026-01-02"),
        outcome("r2", count=7, reported_on="2026-01-03"),
    ]
    evidence = outcome_evidence(
        rows, delivery_id="delivery_1", success_event="success", as_of=date(2026, 1, 4)
    )
    assert evidence.selected is not None
    assert evidence.selected.ref.report_id == "r2"
    assert evidence.usable_total == 7
    dispositions = {entry.ref.report_id: entry.disposition for entry in evidence.audit}
    assert dispositions == {"r1": SUPERSEDED, "r2": SELECTED}


def test_same_day_snapshots_break_ties_by_report_id():
    rows = [
        outcome("r1", count=5, reported_on="2026-01-03"),
        outcome("r2", count=7, reported_on="2026-01-03"),
    ]
    evidence = outcome_evidence(
        rows, delivery_id="delivery_1", success_event="success", as_of=date(2026, 1, 4)
    )
    assert evidence.selected.ref.report_id == "r2"


def test_after_cutoff_snapshot_is_audited_but_not_used():
    rows = [
        outcome("r1", count=5, reported_on="2026-01-02"),
        outcome("r2", count=99, reported_on="2026-01-11"),
    ]
    evidence = outcome_evidence(
        rows, delivery_id="delivery_1", success_event="success", as_of=date(2026, 1, 10)
    )
    assert evidence.usable_total == 5
    late = next(entry for entry in evidence.audit if entry.ref.report_id == "r2")
    assert late.disposition == AFTER_CUTOFF
    assert late.reason == "published after as_of"


def test_pending_snapshot_is_never_converted_to_zero():
    rows = [
        outcome("r1", count=4, reported_on="2026-01-02"),
        outcome("r2", count=None, reported_on="2026-01-03", settles_on="2026-01-20"),
    ]
    evidence = outcome_evidence(
        rows, delivery_id="delivery_1", success_event="success", as_of=date(2026, 1, 10)
    )
    assert evidence.pending is True
    assert evidence.usable_total is None
    assert evidence.settled_subtotal == 0


def test_quality_exclusion_falls_back_to_signed_snapshot():
    rolling = (
        "Operational dashboard export. Rolling 14-day request submissions at "
        "refresh time. Includes repeated household submissions."
    )
    rows = [
        outcome("signed", count=13, reported_on="2026-01-08"),
        outcome("rolling", count=27, reported_on="2026-01-09", definition=rolling),
    ]
    evidence = outcome_evidence(
        rows, delivery_id="delivery_1", success_event="success", as_of=date(2026, 1, 10)
    )
    assert evidence.usable_total == 13
    excluded = next(
        entry for entry in evidence.audit if entry.ref.report_id == "rolling"
    )
    assert excluded.disposition == EXCLUDED_QUALITY
    assert "overlapping export" in excluded.reason


def test_quality_screen_is_narrow():
    assert quality_exclusion(None) is None
    assert quality_exclusion("Qualification review still open for this cohort.") is None
    assert quality_exclusion("Migration reconciliation pending.") is None
    assert (
        quality_exclusion(
            "Rolling 14-day submissions. Includes repeated household submissions."
        )
        is not None
    )


def test_funnel_rows_never_count_as_outcomes():
    rows = [
        outcome("f1", count=50, reported_on="2026-01-02", stage="funnel"),
        outcome("o1", count=5, reported_on="2026-01-03"),
    ]
    evidence = outcome_evidence(
        rows, delivery_id="delivery_1", success_event="success", as_of=date(2026, 1, 10)
    )
    assert [entry.ref.report_id for entry in evidence.audit] == ["o1"]
    assert evidence.usable_total == 5


def test_secondary_requires_exact_metric_name():
    rows = [
        secondary("s1", numerator=1, denominator=10, reported_on="2026-01-02", metric="other"),
        secondary("s2", numerator=3, denominator=25, reported_on="2026-01-03"),
    ]
    evidence = secondary_evidence(
        rows, delivery_id="delivery_1", metric="rate", as_of=date(2026, 1, 10)
    )
    assert evidence.selected.ref.report_id == "s2"
    assert (evidence.settled_numerator, evidence.settled_denominator) == (3, 25)


def test_secondary_latest_pending_is_kept_pending():
    rows = [
        secondary("s1", numerator=4, denominator=20, reported_on="2026-01-02"),
        secondary(
            "s2", numerator=None, denominator=20, reported_on="2026-01-03",
            settles_on="2026-01-20",
        ),
    ]
    evidence = secondary_evidence(
        rows, delivery_id="delivery_1", metric="rate", as_of=date(2026, 1, 10)
    )
    assert evidence.pending is True
    assert evidence.selected.ref.report_id == "s2"
    assert evidence.settled_numerator == 0
    assert evidence.settled_denominator == 0


def _group(*rows: AbTestRow) -> ComparisonGroup:
    by_arm: dict[str, list[AbTestRow]] = {}
    for row in rows:
        by_arm.setdefault(row.arm_id, []).append(row)
    arms = tuple(
        ComparisonArm(arm_id=arm, rows=tuple(items))
        for arm, items in sorted(by_arm.items())
    )
    return ComparisonGroup(
        comparison_id="ab-1",
        arms=arms,
        row_count=len(rows),
        distinct_arm_count=len(arms),
        assignment_methods=("random",),
        changed_element=("opening",),
        held_fixed=("copy",),
        reported_on=(date(2026, 1, 5),),
    )


def _ab_row(arm_id: str, delivery_id: str) -> AbTestRow:
    return AbTestRow(
        comparison_id="ab-1",
        arm_id=arm_id,
        delivery_id=delivery_id,
        assignment_method="random",
        changed_element="opening",
        held_fixed="copy",
        reported_on=date(2026, 1, 5),
    )


def _reports(rows):
    def lookup(delivery_id: str):
        return tuple(row for row in rows if row.delivery_id == delivery_id)

    return lookup


def test_comparison_usable_when_owned_cutoff_client_only_and_settled():
    deliveries = {"d1": delivery("d1", ad_id="ad_1"), "d2": delivery("d2", ad_id="ad_2")}
    outcomes = [
        outcome("o1", count=12, reported_on="2026-01-02", delivery_id="d1"),
        outcome("o2", count=8, reported_on="2026-01-02", delivery_id="d2"),
    ]
    secondaries = [
        secondary("s1", numerator=3, denominator=25, reported_on="2026-01-03", delivery_id="d1"),
        secondary("s2", numerator=1, denominator=25, reported_on="2026-01-03", delivery_id="d2"),
    ]
    evidence = comparison_evidence(
        _group(_ab_row("arm_1", "d1"), _ab_row("arm_2", "d2")),
        request=request(),
        deliveries=deliveries,
        client_delivery_ids=frozenset(deliveries),
        client_ad_ids=frozenset({"ad_1", "ad_2"}),
        outcome_reports=_reports(outcomes),
        secondary_reports=_reports(secondaries),
    )
    assert evidence.status == USABLE
    assert [arm.qualifying_outcomes for arm in evidence.arms] == [12, 8]
    assert [arm.cost_per_outcome for arm in evidence.arms] == [
        Decimal("0.83"),
        Decimal("1.25"),
    ]


def test_comparison_not_owned_when_a_delivery_is_outside_the_case():
    deliveries = {"d1": delivery("d1", ad_id="ad_1")}
    evidence = comparison_evidence(
        _group(_ab_row("arm_1", "d1"), _ab_row("arm_2", "d2")),
        request=request(),
        deliveries=deliveries,
        client_delivery_ids=frozenset({"d1"}),
        client_ad_ids=frozenset({"ad_1"}),
        outcome_reports=lambda delivery_id: (),
        secondary_reports=lambda delivery_id: (),
    )
    assert evidence.status == NOT_OWNED


def test_comparison_pending_when_an_arm_is_settling():
    deliveries = {"d1": delivery("d1", ad_id="ad_1"), "d2": delivery("d2", ad_id="ad_2")}
    outcomes = [
        outcome("o1", count=12, reported_on="2026-01-02", delivery_id="d1"),
        outcome("o2", count=None, reported_on="2026-01-02", delivery_id="d2"),
    ]
    evidence = comparison_evidence(
        _group(_ab_row("arm_1", "d1"), _ab_row("arm_2", "d2")),
        request=request(),
        deliveries=deliveries,
        client_delivery_ids=frozenset(deliveries),
        client_ad_ids=frozenset({"ad_1", "ad_2"}),
        outcome_reports=_reports(outcomes),
        secondary_reports=lambda delivery_id: (),
    )
    assert evidence.status == PENDING
    assert evidence.arms[1].qualifying_outcomes is None
    assert evidence.arms[1].pending is True
