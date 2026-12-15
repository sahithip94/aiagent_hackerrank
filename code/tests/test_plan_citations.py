"""Unit and real-data tests for the citation index."""

from __future__ import annotations

from orchestrate.plan.citations import CitationError, CitationIndex, build_citation_index


def test_index_has_and_require():
    index = CitationIndex(case_id="case_x", ids=frozenset({"case_x", "ad_1"}))
    assert index.has("ad_1")
    assert index.require("ad_1") == "ad_1"
    assert not index.has("ad_2")
    try:
        index.require("ad_2")
    except CitationError as error:
        assert "ad_2" in str(error)
    else:  # pragma: no cover - require must raise
        raise AssertionError("require accepted an unknown ID")


def test_real_case_index_contains_used_records(store):
    index = build_citation_index(store.bundle("case_01", source="sample"))
    for source_id in (
        "case_01",
        "scope_29",
        "ad_13",
        "delivery_01",
        "outcome-report_02",
        "secondary-report_01",
        "ad-limit_01",
        "video-segment_02",
        "ab-test_01",
    ):
        assert index.has(source_id), source_id


def test_real_case_index_excludes_post_cutoff_and_peer_records(store):
    index = build_citation_index(store.bundle("case_164"))
    # Published one day after as_of.
    assert not index.has("outcome-report_1882")

    bundle = store.bundle("case_36")
    assert bundle.peer_deliveries
    peer_index = build_citation_index(bundle)
    assert not peer_index.has(bundle.peer_deliveries[0].delivery_id)
