"""Integration tests for the metric layer against the real dataset.

These tests need ``ORCHESTRATE_DATASET``; see ``conftest.py``. They pin the
counts and the specific cases that the Stage 4A investigation established, so a
future change that silently drops evidence or changes a rule fails loudly.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from decimal import Decimal

from orchestrate.metrics import build_case_metrics
from orchestrate.metrics.models import (
    AFTER_CUTOFF,
    EXCLUDED_QUALITY,
    PARTIAL_WINDOW,
    PENDING,
    PROJECTED,
    UNAVAILABLE,
    USABLE,
)


def _case(scored_metrics, case_id: str):
    return next(metrics for metrics in scored_metrics if metrics.case_id == case_id)


def _pair(case_metrics, ad_id: str, scope_id: str):
    return next(
        pair
        for pair in case_metrics.pairs
        if pair.pair.ad_id == ad_id and pair.pair.scope_id == scope_id
    )


def test_all_scored_cases_build_with_expected_counts(scored_metrics):
    assert len(scored_metrics) == 500
    assert sum(len(case.pairs) for case in scored_metrics) == 1107
    assert Counter(pair.primary.status for case in scored_metrics for pair in case.pairs) == Counter(
        {"confirmed": 1026, "projected": 40, "pending": 31, "unavailable": 10}
    )
    assert Counter(
        pair.secondary.status for case in scored_metrics for pair in case.pairs
    ) == Counter({"confirmed": 1095, "pending": 12})


def test_zero_outcome_cost_pairs_are_unavailable(scored_metrics):
    zero = [
        (case.case_id, pair)
        for case in scored_metrics
        for pair in case.pairs
        if pair.primary.name == "cost_per_outcome"
        and pair.primary.status == UNAVAILABLE
    ]
    assert len(zero) == 10
    assert all(pair.primary.value is None for _, pair in zero)
    assert all(pair.qualifying_outcomes == 0 for _, pair in zero)


def test_rolling_dashboard_exports_never_win(store, scored_metrics):
    case_323 = _case(scored_metrics, "case_323")
    case_164 = _case(scored_metrics, "case_164")
    assert _pair(case_323, "ad_01", "scope_490").qualifying_outcomes == 13
    assert _pair(case_164, "ad_01", "scope_400").qualifying_outcomes == 23

    excluded = [
        entry
        for entry in case_323.audit
        if getattr(entry, "ref", None) and entry.ref.report_id == "outcome-report_5211"
    ]
    assert excluded and excluded[0].disposition == EXCLUDED_QUALITY
    assert "overlapping export" in excluded[0].reason

    late = [
        entry
        for entry in case_164.audit
        if getattr(entry, "ref", None) and entry.ref.report_id == "outcome-report_1882"
    ]
    assert late and late[0].disposition == AFTER_CUTOFF


def test_pending_and_latest_snapshot_examples(store, scored_metrics):
    case_189 = _case(scored_metrics, "case_189")
    assert _pair(case_189, "ad_140", "scope_415").secondary.status == PENDING
    assert _pair(case_189, "ad_139", "scope_415").secondary.meets_limit is True

    case_58 = _case(scored_metrics, "case_58")
    pooled = _pair(case_58, "ad_184", "scope_241")
    assert pooled.primary.status == PENDING
    assert pooled.primary.value is None
    assert pooled.qualifying_outcomes is None


def test_projection_and_per_unit_examples(store, scored_metrics):
    case_54 = _case(scored_metrics, "case_54")
    assert _pair(case_54, "ad_41", "scope_336").primary.value == Decimal("11")
    assert _pair(case_54, "ad_42", "scope_336").primary.value == Decimal("7")
    assert _pair(case_54, "ad_41", "scope_336").primary.status == PROJECTED

    case_59 = _case(scored_metrics, "case_59")
    assert _pair(case_59, "ad_101", "scope_340").primary.value == Decimal("46.65")
    assert _pair(case_59, "ad_102", "scope_340").primary.value == Decimal("26.00")

    case_36 = _case(scored_metrics, "case_36")
    assert _pair(case_36, "ad_09", "scope_1379").primary.value == Decimal("6160.00")
    assert _pair(case_36, "ad_11", "scope_1379").primary.value == Decimal("5600.00")


def test_zero_cap_pairs_are_still_reported(store, scored_metrics):
    zero_cap = [
        pair
        for case in scored_metrics
        for pair in case.pairs
        if store.scopes.get(pair.pair.scope_id).max_spend_usd == 0
    ]
    assert zero_cap, "the dataset contains $0-cap candidate pairs"
    assert all(pair.primary is not None for pair in zero_cap)


def test_pair_has_no_funding_field(scored_metrics):
    pair = scored_metrics[0].pairs[0]
    assert not hasattr(pair, "fundable")


def test_partial_window_is_never_emitted(scored_metrics):
    statuses = {
        pair.primary.status for case in scored_metrics for pair in case.pairs
    } | {
        pair.secondary.status for case in scored_metrics for pair in case.pairs
    }
    assert PARTIAL_WINDOW not in statuses


def test_primary_values_are_decimal_or_none(scored_metrics):
    for case in scored_metrics:
        for pair in case.pairs:
            assert pair.primary.value is None or isinstance(pair.primary.value, Decimal)
            assert pair.secondary.value is None or isinstance(
                pair.secondary.value, Decimal
            )
            assert isinstance(pair.spend_usd, Decimal)


def test_every_pair_cites_evidence(scored_metrics):
    for case in scored_metrics:
        for pair in case.pairs:
            assert pair.evidence_ids
            assert all(isinstance(evidence_id, str) for evidence_id in pair.evidence_ids)


def test_comparisons_are_owned_and_never_declare_a_winner(scored_metrics):
    comparisons = [
        comparison for case in scored_metrics for comparison in case.comparisons
    ]
    assert len(comparisons) == 96
    assert {comparison.status for comparison in comparisons} <= {USABLE, PENDING}
    assert not hasattr(comparisons[0], "winner")
    assert not hasattr(comparisons[0].arms[0], "winner")


def test_metrics_are_deterministic(store):
    first = build_case_metrics(store.bundle("case_01", source="sample"))
    second = build_case_metrics(store.bundle("case_01", source="sample"))
    assert first == second


def test_peer_rows_do_not_affect_client_metrics(store):
    bundle = store.bundle("case_36")
    assert bundle.peer_deliveries, "case_36 has peer deliveries to strip"
    client_delivery_ids = {
        delivery.delivery_id for delivery in bundle.client_deliveries
    }
    client_scope_ids = {scope.scope_id for scope in bundle.scopes}
    stripped = replace(
        bundle,
        peer_scopes=(),
        peer_deliveries=(),
        outcome_reports=tuple(
            report
            for report in bundle.outcome_reports
            if report.delivery_id in client_delivery_ids
        ),
        secondary_reports=tuple(
            report
            for report in bundle.secondary_reports
            if report.delivery_id in client_delivery_ids
        ),
        video_segments=tuple(
            segment
            for segment in bundle.video_segments
            if segment.delivery_id in client_delivery_ids
        ),
        comparisons=tuple(
            group
            for group in bundle.comparisons
            if all(
                row.delivery_id in client_delivery_ids
                for arm in group.arms
                for row in arm.rows
            )
        ),
        ad_limits=tuple(
            limit for limit in bundle.ad_limits if limit.scope_id in client_scope_ids
        ),
    )
    assert build_case_metrics(bundle) == build_case_metrics(stripped)


def test_post_cutoff_rows_do_not_change_metrics(store):
    bundle = store.bundle("case_164")
    late_id = "outcome-report_1882"
    assert any(report.report_id == late_id for report in bundle.outcome_reports)
    without_late = replace(
        bundle,
        outcome_reports=tuple(
            report
            for report in bundle.outcome_reports
            if report.report_id != late_id
        ),
    )

    def decisions(case_metrics):
        return tuple(
            (
                pair.pair,
                pair.spend_usd,
                pair.qualifying_outcomes,
                pair.primary,
                pair.secondary,
            )
            for pair in case_metrics.pairs
        )

    # The late row may appear in the audit, but it must never change a value.
    assert decisions(build_case_metrics(bundle)) == decisions(
        build_case_metrics(without_late)
    )
