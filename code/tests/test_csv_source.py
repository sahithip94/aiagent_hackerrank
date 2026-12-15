"""Tests for the requests CSV loader.

The fixtures are small hand-written CSVs, never the competition file. The
negative cases cover the ways a header or cell could silently shift data.
"""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from orchestrate.data.csv_source import (
    REQUEST_COLUMNS,
    load_requests,
    load_sample_requests,
)
from orchestrate.data.errors import DataFormatError, DatasetNotFoundError

BASE_ROW: dict[str, str] = {
    "case_id": "case_01",
    "campaign_id": "campaign_01",
    "question": "Where should the next dollar go?",
    "as_of": "2026-01-13",
    "decision_deadline": "2026-01-15",
    "budget_usd": "171",
    "objective": "cost_per_outcome",
    "success_event": "first_fulfilled_order",
    "outcome_value_usd": "",
    "incentive_cost_usd": "",
    "secondary_metric": "seven_day_uninstall_rate",
    "secondary_operator": "<=",
    "secondary_limit_pct": "10",
}


def write_requests(
    path: Path,
    rows: list[dict[str, str]],
    columns: tuple[str, ...] = REQUEST_COLUMNS,
) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns))
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, "") for name in columns})
    return path


# --------------------------------------------------------------------------
# happy path
# --------------------------------------------------------------------------


def test_load_requests_returns_typed_records(tmp_path: Path) -> None:
    path = write_requests(tmp_path / "requests.csv", [BASE_ROW])
    (record,) = load_requests(path)

    assert record.case_id == "case_01"
    assert record.campaign_id == "campaign_01"
    assert record.as_of == date(2026, 1, 13)
    assert record.decision_deadline == date(2026, 1, 15)
    assert record.budget_usd == Decimal("171")
    assert isinstance(record.budget_usd, Decimal)
    assert record.secondary_limit_pct == 10
    assert record.outcome_value_usd is None
    assert record.incentive_cost_usd is None


def test_optional_money_values_are_parsed(tmp_path: Path) -> None:
    row = dict(BASE_ROW, outcome_value_usd="26.50", incentive_cost_usd="0.55")
    path = write_requests(tmp_path / "requests.csv", [row])
    (record,) = load_requests(path)
    assert record.outcome_value_usd == Decimal("26.50")
    assert record.incentive_cost_usd == Decimal("0.55")


def test_header_only_file_returns_no_records(tmp_path: Path) -> None:
    path = write_requests(tmp_path / "requests.csv", [])
    assert load_requests(path) == ()


# --------------------------------------------------------------------------
# missing / malformed input
# --------------------------------------------------------------------------


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(DatasetNotFoundError):
        load_requests(tmp_path / "absent.csv")


def test_empty_file_raises(tmp_path: Path) -> None:
    path = tmp_path / "requests.csv"
    path.write_text("", encoding="utf-8")
    with pytest.raises(DataFormatError):
        load_requests(path)


def test_missing_column_names_the_column(tmp_path: Path) -> None:
    columns = tuple(name for name in REQUEST_COLUMNS if name != "secondary_metric")
    path = write_requests(tmp_path / "requests.csv", [BASE_ROW], columns=columns)
    with pytest.raises(DataFormatError) as excinfo:
        load_requests(path)
    assert excinfo.value.column == "secondary_metric"


def test_unexpected_column_is_rejected(tmp_path: Path) -> None:
    columns = REQUEST_COLUMNS + ("surprise",)
    path = write_requests(tmp_path / "requests.csv", [BASE_ROW], columns=columns)
    with pytest.raises(DataFormatError) as excinfo:
        load_requests(path)
    assert excinfo.value.column == "surprise"


def test_reordered_header_is_rejected(tmp_path: Path) -> None:
    columns = tuple(reversed(REQUEST_COLUMNS))
    path = write_requests(tmp_path / "requests.csv", [BASE_ROW], columns=columns)
    with pytest.raises(DataFormatError) as excinfo:
        load_requests(path)
    assert "order" in str(excinfo.value)


def test_duplicate_case_id_is_rejected(tmp_path: Path) -> None:
    path = write_requests(tmp_path / "requests.csv", [BASE_ROW, BASE_ROW])
    with pytest.raises(DataFormatError) as excinfo:
        load_requests(path)
    assert excinfo.value.column == "case_id"
    assert "duplicate" in str(excinfo.value)
    assert excinfo.value.row == 3


def test_bad_money_value_names_the_column(tmp_path: Path) -> None:
    row = dict(BASE_ROW, budget_usd="1,200")
    path = write_requests(tmp_path / "requests.csv", [row])
    with pytest.raises(DataFormatError) as excinfo:
        load_requests(path)
    assert excinfo.value.column == "budget_usd"


def test_percentage_written_with_zero_fraction_is_accepted(tmp_path: Path) -> None:
    row = dict(BASE_ROW, secondary_limit_pct="10.0")
    path = write_requests(tmp_path / "requests.csv", [row])
    (record,) = load_requests(path)
    assert record.secondary_limit_pct == 10
    assert isinstance(record.secondary_limit_pct, int)


def test_fractional_percentage_is_rejected(tmp_path: Path) -> None:
    row = dict(BASE_ROW, secondary_limit_pct="10.5")
    path = write_requests(tmp_path / "requests.csv", [row])
    with pytest.raises(DataFormatError) as excinfo:
        load_requests(path)
    assert excinfo.value.column == "secondary_limit_pct"


def test_bad_date_names_the_column(tmp_path: Path) -> None:
    row = dict(BASE_ROW, as_of="13/01/2026")
    path = write_requests(tmp_path / "requests.csv", [row])
    with pytest.raises(DataFormatError) as excinfo:
        load_requests(path)
    assert excinfo.value.column == "as_of"


def test_extra_values_in_a_row_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "requests.csv"
    header = ",".join(REQUEST_COLUMNS)
    values = [
        BASE_ROW[name] for name in REQUEST_COLUMNS
    ] + ["unexpected"]
    path.write_text(
        f"{header}\n{','.join(values)}\n", encoding="utf-8"
    )
    with pytest.raises(DataFormatError) as excinfo:
        load_requests(path)
    assert "more values" in str(excinfo.value)


# --------------------------------------------------------------------------
# optional sample file
# --------------------------------------------------------------------------


def test_sample_requests_are_optional(tmp_path: Path) -> None:
    assert load_sample_requests(None) is None

    path = write_requests(
        tmp_path / "sample.csv", [dict(BASE_ROW, case_id="case_02")]
    )
    records = load_sample_requests(path)
    assert records is not None
    assert records[0].case_id == "case_02"
