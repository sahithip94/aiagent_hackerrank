"""End-to-end tests for the CLI entry point."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

import main as entrypoint  # noqa: E402
from orchestrate.plan.row import HEADER  # noqa: E402


def test_sample_run_writes_csv_and_traces(tmp_path, dataset_root):
    output = tmp_path / "output.csv"
    traces = tmp_path / "traces"
    code = entrypoint.main(
        [
            "--data-dir",
            str(dataset_root),
            "--source",
            "sample",
            "--output",
            str(output),
            "--traces-dir",
            str(traces),
            "--log-level",
            "ERROR",
        ]
    )
    assert code == 0

    rows = list(csv.DictReader(output.open(encoding="utf-8")))
    assert len(rows) == 37
    assert list(rows[0]) == list(HEADER)
    assert len({row["case_id"] for row in rows}) == 37
    json_columns = (
        "allocations_json",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
    )
    for row in rows:
        for column in json_columns:
            assert isinstance(json.loads(row[column]), list)

    trace_files = sorted(traces.glob("*.json"))
    assert len(trace_files) == 37
    payload = json.loads(trace_files[0].read_text(encoding="utf-8"))
    assert payload["schema"] == "orchestrate.trace.v1"


def test_missing_dataset_argument_is_a_configuration_error(tmp_path, monkeypatch):
    monkeypatch.delenv("ORCHESTRATE_DATA_DIR", raising=False)
    with pytest.raises(SystemExit) as raised:
        entrypoint.main(["--source", "sample", "--output", str(tmp_path / "o.csv")])
    assert raised.value.code == 2


def test_nonexistent_dataset_returns_2(tmp_path):
    code = entrypoint.main(
        [
            "--data-dir",
            str(tmp_path / "missing"),
            "--source",
            "sample",
            "--output",
            str(tmp_path / "output.csv"),
            "--traces-dir",
            str(tmp_path / "traces"),
            "--log-level",
            "ERROR",
        ]
    )
    assert code == 2
    assert not (tmp_path / "output.csv").exists()
