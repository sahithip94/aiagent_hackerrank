"""Tests for the experimental interpretation adapter."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from orchestrate.nl.adapter import AdaptedCase, AdapterError, AdaptationClarification, adapt_case
from orchestrate.nl.validator import NormalizedRequest


def interpretation(**overrides) -> NormalizedRequest:
    base = dict(
        campaign_id="campaign_01",
        reference_case_id="case_02",
        budget_usd=Decimal("150"),
        include_scope_ids=(),
        exclude_scope_ids=(),
        objective=None,
        success_event=None,
        secondary_constraint=None,
        creative_requested=False,
        comparison_requested=False,
    )
    base.update(overrides)
    return NormalizedRequest(**base)


def test_adapt_restricts_scopes_and_client_evidence(store):
    bundle = store.bundle("case_02", source="sample")
    result = adapt_case(
        bundle,
        interpretation(
            include_scope_ids=("scope_54",),
            exclude_scope_ids=("scope_35", "scope_40"),
        ),
    )
    assert isinstance(result, AdaptedCase)
    adapted = result.bundle
    assert tuple(scope.scope_id for scope in adapted.scopes) == ("scope_54",)
    assert all(
        delivery.scope_id == "scope_54" for delivery in adapted.client_deliveries
    )
    kept_delivery_ids = {
        delivery.delivery_id for delivery in adapted.client_deliveries
    }
    for report in adapted.outcome_reports:
        assert (
            report.delivery_id in kept_delivery_ids
            or report.delivery_id in {d.delivery_id for d in bundle.peer_deliveries}
        )
    assert all(row.scope_id == "scope_54" for row in adapted.ad_limits)
    assert result.removed_scope_ids == ("scope_35", "scope_40", "scope_64")
    assert any("scope_64" in note for note in result.notes)


def test_adapt_applies_the_explicit_budget(store):
    bundle = store.bundle("case_02", source="sample")
    result = adapt_case(bundle, interpretation(budget_usd=Decimal("150")))
    assert isinstance(result, AdaptedCase)
    assert result.bundle.request.budget_usd == Decimal("150")


def test_adapt_preserves_ad_level_and_scope_caps(store):
    bundle = store.bundle("case_02", source="sample")
    original_limits = {
        (row.scope_id, row.ad_id, row.limit_id): row for row in bundle.ad_limits
    }
    result = adapt_case(bundle, interpretation(include_scope_ids=("scope_54",)))
    assert isinstance(result, AdaptedCase)
    for row in result.bundle.ad_limits:
        key = (row.scope_id, row.ad_id, row.limit_id)
        assert original_limits[key] == row
    adapted_scope = result.bundle.scopes[0]
    original_scope = next(s for s in bundle.scopes if s.scope_id == adapted_scope.scope_id)
    assert adapted_scope.max_spend_usd == original_scope.max_spend_usd
    assert adapted_scope.eligible == original_scope.eligible


def test_adapt_does_not_mutate_the_store(store):
    before = tuple(store.scopes.for_case("case_02"))
    bundle = store.bundle("case_02", source="sample")
    adapt_case(bundle, interpretation(include_scope_ids=("scope_54",)))
    assert tuple(store.scopes.for_case("case_02")) == before


def test_adapt_requests_clarification_when_no_scope_remains(store):
    bundle = store.bundle("case_02", source="sample")
    result = adapt_case(
        bundle,
        interpretation(
            exclude_scope_ids=("scope_35", "scope_40", "scope_54", "scope_64")
        ),
    )
    assert isinstance(result, AdaptationClarification)
    assert result.code == "no_scope"
    assert result.question


def test_adapt_rejects_a_conflicting_objective(store):
    bundle = store.bundle("case_02", source="sample")
    with pytest.raises(AdapterError):
        adapt_case(bundle, interpretation(objective="net_value"))


def test_adapt_inherits_budget_with_an_explicit_note(store):
    bundle = store.bundle("case_02", source="sample")
    result = adapt_case(bundle, interpretation(budget_usd=None))
    assert isinstance(result, AdaptedCase)
    assert result.bundle.request.budget_usd == bundle.request.budget_usd
    assert any("budget not supplied" in note for note in result.notes)


def test_adapt_applies_an_explicit_secondary_limit(store):
    bundle = store.bundle("case_02", source="sample")
    result = adapt_case(
        bundle,
        interpretation(
            secondary_constraint=(
                "kit_request_rejection_rate",
                "<=",
                Decimal("5"),
            )
        ),
    )
    assert isinstance(result, AdaptedCase)
    assert result.bundle.request.secondary_limit_pct == 5


def test_adapt_requests_clarification_for_a_fractional_limit(store):
    bundle = store.bundle("case_02", source="sample")
    result = adapt_case(
        bundle,
        interpretation(
            secondary_constraint=(
                "kit_request_rejection_rate",
                "<=",
                Decimal("7.5"),
            )
        ),
    )
    assert isinstance(result, AdaptationClarification)
    assert result.code == "secondary_limit"


def test_adapt_keeps_peer_evidence(store):
    bundle = store.bundle("case_36")
    assert bundle.peer_deliveries
    result = adapt_case(
        bundle,
        interpretation(
            campaign_id="campaign_02",
            reference_case_id="case_36",
            include_scope_ids=(bundle.scopes[0].scope_id,),
        ),
    )
    assert isinstance(result, AdaptedCase)
    assert result.bundle.peer_deliveries == bundle.peer_deliveries
    assert result.bundle.peer_scopes == bundle.peer_scopes


def test_acceptance_ikea_new_york_only_excludes_chicago(store):
    from orchestrate.allocation import build_allocation
    from orchestrate.metrics import build_case_metrics
    from orchestrate.plan import build_final_row

    bundle = store.bundle("case_02", source="sample")

    def run(adapted_bundle):
        metrics = build_case_metrics(adapted_bundle)
        plan = build_allocation(adapted_bundle, metrics)
        row = build_final_row(adapted_bundle, metrics, plan)
        return metrics, plan, row

    # Control: at $150 with no location restriction, Chicago is funded.
    control_bundle = replace(
        bundle, request=replace(bundle.request, budget_usd=Decimal("150"))
    )
    _, control_plan, _ = run(control_bundle)
    assert any(
        allocation.pair.scope_id == "scope_40" for allocation in control_plan.allocations
    )

    result = adapt_case(
        bundle,
        interpretation(
            include_scope_ids=("scope_54",),
            exclude_scope_ids=("scope_35", "scope_40"),
        ),
    )
    assert isinstance(result, AdaptedCase)
    metrics, plan, row = run(result.bundle)

    assert {allocation.pair.scope_id for allocation in plan.allocations} == {"scope_54"}
    assert all(
        allocation.pair.scope_id not in {"scope_35", "scope_40"}
        for allocation in plan.allocations
    )
    assert plan.unallocated_usd == Decimal("73")
    assert sum(
        (allocation.amount_usd for allocation in plan.allocations), Decimal("0")
    ) + plan.unallocated_usd == Decimal("150")

    funded = {allocation.pair: allocation for allocation in plan.allocations}
    for key in funded:
        pair = next(pair for pair in metrics.pairs if pair.pair == key)
        assert pair.secondary.meets_limit is True

    cited = {reference.source_id for reference in row.evidence_refs}
    assert "scope_54" in cited
    assert "scope_40" not in cited
    assert "delivery_16" not in cited
    assert row.rationale
