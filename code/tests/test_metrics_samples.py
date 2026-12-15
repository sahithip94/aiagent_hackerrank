"""Golden test: every metric object of the 37 worked sample answers.

The sample set is the only published worked plan, so it is the acceptance gate
for Stage 4A. It contains 270 metric objects across 37 cases. This test
compares every contract field and fails with a readable diff.

The sample answers contain only the plain objective families (no projection,
per-unit, zero-count, multi-delivery or rolling-export examples). Those are
covered by the unit and real-case tests instead.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from decimal import Decimal

from orchestrate.data.store import DatasetStore
from orchestrate.metrics.models import CaseMetrics


def _dec(value) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _metric_problems(case_id: str, pair, expected: dict) -> list[tuple]:
    problems: list[tuple] = []
    key = (case_id, pair.pair.ad_id, pair.pair.scope_id)
    primary = expected["primary"]
    secondary = expected["secondary"]

    checks = (
        ("primary.name", pair.primary.name, primary["name"]),
        ("primary.value", _dec(pair.primary.value), _dec(primary["value"])),
        ("primary.unit", pair.primary.unit, primary["unit"]),
        ("primary.status", pair.primary.status, primary["status"]),
        ("secondary.name", pair.secondary.name, secondary["name"]),
        ("secondary.value", _dec(pair.secondary.value), _dec(secondary["value"])),
        ("secondary.unit", pair.secondary.unit, secondary["unit"]),
        ("secondary.status", pair.secondary.status, secondary["status"]),
        ("secondary.operator", pair.secondary.operator, secondary["operator"]),
        ("secondary.limit", _dec(pair.secondary.limit), _dec(secondary["limit"])),
        (
            "secondary.meets_limit",
            pair.secondary.meets_limit,
            secondary["meets_limit"],
        ),
    )
    for field, actual, wanted in checks:
        if actual != wanted:
            problems.append((*key, field, actual, wanted))
    return problems


def test_all_37_golden_cases_and_270_metrics(
    store: DatasetStore, sample_metrics: tuple[CaseMetrics, ...]
) -> None:
    output_path = store.dataset_root / "sample_output.csv"
    rows = list(csv.DictReader(output_path.open(encoding="utf-8")))
    assert len(rows) == 37
    assert len(sample_metrics) == 37

    by_case = {metrics.case_id: metrics for metrics in sample_metrics}
    problems: list[tuple] = []
    total = 0
    primary_names: Counter = Counter()
    secondary_statuses: Counter = Counter()

    for row in rows:
        case_id = row["case_id"]
        case_metrics = by_case[case_id]
        expected_metrics = json.loads(row["decision_metrics_json"])
        ours = {
            (pair.pair.ad_id, pair.pair.scope_id): pair
            for pair in case_metrics.pairs
        }
        theirs = {
            (metric["ad_variant_id"], metric["scope"]["scope_id"]): metric
            for metric in expected_metrics
        }
        if set(ours) != set(theirs):
            problems.append(
                (case_id, "pair set", sorted(set(ours) ^ set(theirs)))
            )
        for key in sorted(set(ours) & set(theirs)):
            total += 1
            problems.extend(_metric_problems(case_id, ours[key], theirs[key]))
            primary_names[ours[key].primary.name] += 1
            secondary_statuses[ours[key].secondary.status] += 1

    assert total == 270, f"expected 270 metrics, compared {total}"
    assert primary_names == Counter(
        {"cost_per_outcome": 244, "net_value": 16, "max_confirmed_outcomes": 10}
    )
    assert secondary_statuses == Counter({"confirmed": 206, "pending": 64})
    assert not problems, "\n".join(str(problem) for problem in problems[:30])
