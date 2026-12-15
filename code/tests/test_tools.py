"""Tests for the read-only tools facade."""

from __future__ import annotations

from orchestrate import tools
from orchestrate.allocation import build_allocation
from orchestrate.metrics import build_case_metrics
from orchestrate.plan import HEADER, build_final_row, final_row_to_output


def test_request_ids(store):
    assert len(tools.request_ids(store, source="sample")) == 37
    assert len(tools.request_ids(store, source="scored")) == 500


def test_facade_matches_direct_calls(store):
    bundle = tools.load_case(store, "case_01", source="sample")
    assert bundle == store.bundle("case_01", source="sample")

    metrics = tools.case_metrics(bundle)
    assert metrics == build_case_metrics(bundle)

    plan = tools.allocation(bundle, metrics)
    assert plan == build_allocation(bundle, metrics)

    row = tools.final_row(bundle, metrics, plan)
    assert row == build_final_row(bundle, metrics, plan)
    assert tuple(tools.output_record(row)) == HEADER
    assert tools.output_record(row) == final_row_to_output(row)


def test_brief_for(store):
    bundle = tools.load_case(store, "case_01", source="sample")
    brief = tools.brief_for(store, bundle.request.campaign_id)
    assert brief.campaign_id == bundle.request.campaign_id
