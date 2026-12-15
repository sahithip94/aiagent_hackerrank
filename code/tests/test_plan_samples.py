"""Structural comparison with the 37 worked sample answers.

Exact prose is human judgment and is not compared. The checked structure is:
which cases ask for a creative idea or a comparison, which A/B comparisons are
analyzed, full evidence resolvability, and one selected outcome/secondary report
per candidate pair.
"""

from __future__ import annotations

import csv
import json

from orchestrate.plan import build_final_row


def _kind(source_id: str) -> str:
    return source_id.rsplit("_", 1)[0] if "_" in source_id else source_id


def test_structures_match_all_37_samples(store):
    rows = list(
        csv.DictReader(
            (store.dataset_root / "sample_output.csv").open(encoding="utf-8")
        )
    )
    assert len(rows) == 37

    sample_creative = {
        row["case_id"]
        for row in rows
        if json.loads(row["creative_recommendations_json"])
    }
    sample_comparison = {
        row["case_id"] for row in rows if json.loads(row["comparisons_json"])
    }
    sample_analyzed = {
        (row["case_id"], entry["comparison_id"])
        for row in rows
        for entry in json.loads(row["comparisons_json"])
        if entry["status"] == "analyzed"
    }

    ours_creative: set[str] = set()
    ours_comparison: set[str] = set()
    ours_analyzed: set[tuple[str, str]] = set()

    for row in rows:
        final = build_final_row(store.bundle(row["case_id"], source="sample"))
        if final.creative_recommendations:
            ours_creative.add(row["case_id"])
        if final.comparisons:
            ours_comparison.add(row["case_id"])
        for entry in final.comparisons:
            if entry.status == "analyzed":
                ours_analyzed.add((row["case_id"], entry.comparison_id))

        kinds = [_kind(ref.source_id) for ref in final.evidence_refs]
        assert kinds.count("outcome-report") == len(final.decision_metrics)
        assert kinds.count("secondary-report") == len(final.decision_metrics)
        assert final.evidence_refs, row["case_id"]
        assert final.rationale.strip(), row["case_id"]

    assert ours_creative == sample_creative
    assert ours_comparison == sample_comparison
    assert ours_analyzed == sample_analyzed
    assert len(ours_analyzed) == 2
