"""Unit tests for configuration, CSV writing, trace writing and logging."""

from __future__ import annotations

import csv
import io
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from orchestrate.plan.row import HEADER
from orchestrate.utils import (
    RunConfig,
    configure_logging,
    jsonable,
    resolve_config,
    write_output_csv,
    write_trace,
)


def fake_row(case_id: str = "case_x") -> dict[str, str]:
    return {
        "case_id": case_id,
        "allocations_json": '[{"ad_variant_id":"ad_1","scope":{"scope_id":"scope_1"},"allocation_usd":55}]',
        "unallocated_budget_usd": "15",
        "decision_metrics_json": "[]",
        "creative_recommendations_json": "[]",
        "comparisons_json": "[]",
        "evidence_refs_json": "[]",
        "rationale": "Fund ad_1; keep it simple.",
    }


def test_config_from_argument(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = resolve_config(["--data-dir", str(tmp_path / "dataset")])
    assert config == RunConfig(
        dataset_dir=tmp_path / "dataset",
        output_path=tmp_path / "output.csv",
        traces_dir=Path(__file__).resolve().parents[1] / "traces",
        source="scored",
        log_level="INFO",
    )


def test_config_from_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("ORCHESTRATE_DATA_DIR", str(tmp_path / "dataset"))
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    config = resolve_config([])
    assert config.dataset_dir == tmp_path / "dataset"
    assert config.log_level == "WARNING"


def test_sample_run_defaults_to_sample_traces(tmp_path):
    config = resolve_config(
        ["--data-dir", str(tmp_path), "--source", "sample"]
    )
    assert config.traces_dir.name == "sample"
    assert config.traces_dir.parent.name == "traces"


def test_missing_dataset_is_a_configuration_error(monkeypatch):
    monkeypatch.delenv("ORCHESTRATE_DATA_DIR", raising=False)
    with pytest.raises(SystemExit) as error:
        resolve_config([])
    assert error.value.code == 2


def test_logging_returns_solution_logger():
    logger = configure_logging("WARNING")
    assert logger.name == "orchestrate"


def test_csv_writer_writes_contract_rows(tmp_path):
    path = tmp_path / "output.csv"
    rows = [fake_row("case_a"), fake_row("case_b")]
    count = write_output_csv(path, rows)
    assert count == 2
    raw = path.read_bytes()
    assert b"\r\n" not in raw
    text = raw.decode("utf-8")
    lines = text.split("\n")
    assert lines[0] == ",".join(HEADER)
    assert len([line for line in lines if line]) == 3
    parsed = list(csv.DictReader(io.StringIO(text)))
    assert [row["case_id"] for row in parsed] == ["case_a", "case_b"]
    # The JSON cell survives the CSV quoting byte-for-byte (compact, no spaces).
    assert parsed[0]["allocations_json"] == rows[0]["allocations_json"]


def test_csv_writer_rejects_duplicates_and_bad_columns(tmp_path):
    with pytest.raises(ValueError):
        write_output_csv(tmp_path / "a.csv", [fake_row("same"), fake_row("same")])
    missing = fake_row()
    del missing["rationale"]
    with pytest.raises(ValueError):
        write_output_csv(tmp_path / "b.csv", [missing])
    extra = fake_row()
    extra["unexpected"] = "x"
    with pytest.raises(ValueError):
        write_output_csv(tmp_path / "c.csv", [extra])
    assert not (tmp_path / "a.csv").exists()
    assert not (tmp_path / "b.csv").exists()
    assert not (tmp_path / "c.csv").exists()


def test_trace_writer_round_trips(tmp_path):
    payload = json.dumps({"case_id": "case_x", "value": "1.50"})
    path = write_trace(tmp_path / "traces", case_id="case_x", payload_json=payload)
    assert path.name == "case_x.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "case_id": "case_x",
        "value": "1.50",
    }
    assert path.read_bytes().endswith(b"\n")


def test_trace_writer_rejects_invalid_json(tmp_path):
    with pytest.raises(json.JSONDecodeError):
        write_trace(tmp_path / "traces", case_id="case_x", payload_json="{not json")
    assert not (tmp_path / "traces" / "case_x.json").exists()


def test_jsonable_is_exact_and_deterministic():
    value = {
        "money": Decimal("55.50"),
        "when": date(2026, 1, 2),
        "items": (Decimal("1.25"), None),
    }
    assert jsonable(value) == {
        "money": "55.50",
        "when": "2026-01-02",
        "items": ["1.25", None],
    }
