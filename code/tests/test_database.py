"""Tests for read-only access and schema verification.

The fixtures build a tiny database with known columns so each mismatch can be
tested independently: missing table, missing column, extra column, wrong type.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from orchestrate.data.database import (
    Database,
    ColumnSpec,
    TableSpec,
    INTEGER_AFFINITY,
    MONEY_AFFINITY,
    TEXT_AFFINITY,
    sqlite_affinity,
)
from orchestrate.data.errors import (
    ColumnMismatchError,
    DataLayerError,
    DatasetNotFoundError,
    TableNotFoundError,
    UnexpectedRowCountError,
)

WIDGET_SPEC = TableSpec(
    table="widget",
    columns=(
        ColumnSpec("widget_id", TEXT_AFFINITY),
        ColumnSpec("amount", MONEY_AFFINITY),
        ColumnSpec("label", TEXT_AFFINITY),
        ColumnSpec("flag", INTEGER_AFFINITY),
    ),
)

BASE_DDL = """
CREATE TABLE widget (
    widget_id TEXT PRIMARY KEY NOT NULL,
    amount REAL NOT NULL,
    label TEXT,
    flag INTEGER
)
"""


def make_database(
    path: Path,
    *,
    ddl: str = BASE_DDL,
    rows: tuple[tuple[object, ...], ...] = (
        ("w1", 12.5, "alpha", 1),
        ("w2", 0.0, None, 0),
    ),
) -> Path:
    connection = sqlite3.connect(path)
    try:
        connection.execute(ddl)
        connection.executemany(
            "INSERT INTO widget (widget_id, amount, label, flag) VALUES (?, ?, ?, ?)",
            rows,
        )
        connection.commit()
    finally:
        connection.close()
    return path


# --------------------------------------------------------------------------
# affinity helper
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "declared,expected",
    [
        ("INTEGER", "INTEGER"),
        ("BIGINT", "INTEGER"),
        ("TEXT", "TEXT"),
        ("VARCHAR(10)", "TEXT"),
        ("REAL", "REAL"),
        ("DOUBLE", "REAL"),
        ("DECIMAL(10,2)", "NUMERIC"),
        ("BLOB", "BLOB"),
        ("", "BLOB"),
    ],
)
def test_sqlite_affinity(declared: str, expected: str) -> None:
    assert sqlite_affinity(declared) == expected


# --------------------------------------------------------------------------
# happy path
# --------------------------------------------------------------------------


def test_reads_rows_and_returns_named_columns(tmp_path: Path) -> None:
    path = make_database(tmp_path / "widgets.sqlite")
    with Database(path, spec=WIDGET_SPEC) as db:
        rows = db.read_all()
        assert len(rows) == 2
        assert rows[0]["widget_id"] == "w1"
        assert rows[0]["amount"] == 12.5
        assert db.table_columns() == {
            "widget_id": "TEXT",
            "amount": "REAL",
            "label": "TEXT",
            "flag": "INTEGER",
        }


def test_query_one_requires_exactly_one_row(tmp_path: Path) -> None:
    path = make_database(tmp_path / "widgets.sqlite")
    with Database(path, spec=WIDGET_SPEC) as db:
        row = db.query_one("SELECT * FROM widget WHERE widget_id = ?", ("w1",))
        assert row["label"] == "alpha"
        with pytest.raises(UnexpectedRowCountError) as excinfo:
            db.query_one("SELECT * FROM widget WHERE widget_id = ?", ("nope",))
        assert excinfo.value.actual == 0
        with pytest.raises(UnexpectedRowCountError):
            db.query_one("SELECT * FROM widget")


def test_integer_money_is_accepted(tmp_path: Path) -> None:
    ddl = BASE_DDL.replace("amount REAL", "amount INTEGER")
    path = make_database(
        tmp_path / "widgets.sqlite",
        ddl=ddl,
        rows=(("w1", 120, "alpha", 1),),
    )
    with Database(path, spec=WIDGET_SPEC) as db:
        assert db.read_all()[0]["amount"] == 120


def test_numeric_money_is_accepted(tmp_path: Path) -> None:
    ddl = BASE_DDL.replace("amount REAL", "amount DECIMAL(10,2)")
    path = make_database(
        tmp_path / "widgets.sqlite",
        ddl=ddl,
        rows=(("w1", 12.5, "alpha", 1),),
    )
    with Database(path, spec=WIDGET_SPEC) as db:
        assert db.read_all()[0]["amount"] == 12.5


# --------------------------------------------------------------------------
# missing files, tables, columns and types
# --------------------------------------------------------------------------


def test_missing_database_file(tmp_path: Path) -> None:
    with pytest.raises(DatasetNotFoundError):
        Database(tmp_path / "absent.sqlite", spec=WIDGET_SPEC)


def test_missing_table_names_database_and_table(tmp_path: Path) -> None:
    path = tmp_path / "widgets.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE other (id TEXT)")
    connection.commit()
    connection.close()

    with pytest.raises(TableNotFoundError) as excinfo:
        Database(path, spec=WIDGET_SPEC)
    assert excinfo.value.database == "widgets.sqlite"
    assert excinfo.value.table == "widget"
    assert "widget" in str(excinfo.value)


def test_missing_column_is_named(tmp_path: Path) -> None:
    ddl = """
    CREATE TABLE widget (
        widget_id TEXT PRIMARY KEY NOT NULL,
        amount REAL NOT NULL,
        flag INTEGER
    )
    """
    path = tmp_path / "widgets.sqlite"
    connection = sqlite3.connect(path)
    connection.execute(ddl)
    connection.commit()
    connection.close()

    with pytest.raises(ColumnMismatchError) as excinfo:
        Database(path, spec=WIDGET_SPEC)
    assert excinfo.value.column == "label"
    assert "widgets.sqlite" in str(excinfo.value)
    assert "label" in str(excinfo.value)


def test_unexpected_column_is_rejected(tmp_path: Path) -> None:
    ddl = BASE_DDL.replace(
        "flag INTEGER", "flag INTEGER, surprise TEXT"
    )
    path = make_database(tmp_path / "widgets.sqlite", ddl=ddl)
    with pytest.raises(ColumnMismatchError) as excinfo:
        Database(path, spec=WIDGET_SPEC)
    assert excinfo.value.column == "surprise"
    assert "discarded" in str(excinfo.value)


def test_incompatible_declared_type_is_named(tmp_path: Path) -> None:
    ddl = BASE_DDL.replace("amount REAL", "amount TEXT")
    path = make_database(
        tmp_path / "widgets.sqlite", ddl=ddl, rows=(("w1", "12.5", "a", 1),)
    )
    with pytest.raises(ColumnMismatchError) as excinfo:
        Database(path, spec=WIDGET_SPEC)
    assert excinfo.value.database == "widgets.sqlite"
    assert excinfo.value.table == "widget"
    assert excinfo.value.column == "amount"
    assert "affinity" in str(excinfo.value)


# --------------------------------------------------------------------------
# read-only guarantees and lifecycle
# --------------------------------------------------------------------------


def test_connection_is_read_only(tmp_path: Path) -> None:
    path = make_database(tmp_path / "widgets.sqlite")
    with Database(path, spec=WIDGET_SPEC) as db:
        with pytest.raises(sqlite3.OperationalError):
            db.query("INSERT INTO widget VALUES ('w3', 1.0, 'x', 0)")


def test_context_manager_closes_connection(tmp_path: Path) -> None:
    path = make_database(tmp_path / "widgets.sqlite")
    db = Database(path, spec=WIDGET_SPEC)
    with db:
        assert db.read_all()
    with pytest.raises(DataLayerError):
        db.query("SELECT 1")
    db.close()  # idempotent
