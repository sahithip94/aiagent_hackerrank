"""Read-only SQLite access with strict schema verification.

Two jobs
--------
1. **Open safely.** Every connection uses SQLite's read-only URI mode and
   ``PRAGMA query_only``, so a loader bug cannot write to the official dataset.
2. **Check the schema first.** Before any row is read, the actual table name,
   column names, and declared column types are compared with the expected
   specification. A mismatch raises an error naming the database, table, and
   column. Extra columns are an error too: otherwise the loader would silently
   discard data it does not understand.

This module is a **load-time primitive**. After ``DatasetStore`` has loaded a
table into typed records, application code reads those records from memory and
never calls this class again.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from orchestrate.data.errors import (
    ColumnMismatchError,
    DataLayerError,
    DatasetNotFoundError,
    TableNotFoundError,
    UnexpectedRowCountError,
)

#: SQLite affinity groups accepted for a text column.
TEXT_AFFINITY = frozenset({"TEXT"})
#: SQLite affinity groups accepted for an integer column.
INTEGER_AFFINITY = frozenset({"INTEGER"})
#: Money can be stored as REAL (the current schema) or as INTEGER/NUMERIC.
MONEY_AFFINITY = frozenset({"REAL", "INTEGER", "NUMERIC"})


def sqlite_affinity(declared_type: str) -> str:
    """Return SQLite's affinity for a declared column type.

    This follows the five affinity rules documented by SQLite. It is used to
    answer "is the declared type compatible with what the loader expects?"
    without demanding one exact spelling (``REAL`` and ``DOUBLE`` are both
    numeric, for example).
    """
    text = declared_type.upper()
    if "INT" in text:
        return "INTEGER"
    if "CHAR" in text or "CLOB" in text or "TEXT" in text:
        return "TEXT"
    if "BLOB" in text or text == "":
        return "BLOB"
    if "REAL" in text or "FLOA" in text or "DOUB" in text:
        return "REAL"
    return "NUMERIC"


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    """One expected column: its name and the affinities we can read."""

    name: str
    affinity: frozenset[str]


@dataclass(frozen=True, slots=True)
class TableSpec:
    """The expected table name and columns, in schema order."""

    table: str
    columns: tuple[ColumnSpec, ...]

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)


class Database:
    """A read-only connection to one SQLite file.

    Construction opens the file and verifies the schema immediately, so a
    broken dataset fails before any loader starts converting rows.
    """

    def __init__(self, path: str | Path, *, spec: TableSpec) -> None:
        self._path = Path(path)
        self._spec = spec
        self._connection: sqlite3.Connection | None = None
        self._columns: dict[str, str] = {}

        if not self._path.is_file():
            raise DatasetNotFoundError(self._path, "database file does not exist")

        uri = f"file:{self._path.as_posix()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        self._connection = connection
        try:
            self.verify_schema()
        except Exception:
            self.close()
            raise

    # ------------------------------------------------------------------
    # identity
    # ------------------------------------------------------------------

    @property
    def path(self) -> Path:
        return self._path

    @property
    def database_name(self) -> str:
        return self._path.name

    @property
    def spec(self) -> TableSpec:
        return self._spec

    # ------------------------------------------------------------------
    # schema verification
    # ------------------------------------------------------------------

    def table_columns(self, table: str | None = None) -> dict[str, str]:
        """Return ``{column_name: declared_type}`` for the requested table."""
        name = table or self._spec.table
        quoted = name.replace('"', '""')
        rows = self._connection.execute(  # type: ignore[union-attr]
            f'PRAGMA table_info("{quoted}")'
        ).fetchall()
        return {row["name"]: row["type"] for row in rows}

    def verify_schema(self) -> None:
        """Compare the live schema with the expected specification.

        Order of checks: table, missing columns, unexpected columns, then
        declared-type compatibility. Each failure names the database, table and
        (where relevant) column.
        """
        database = self.database_name
        table = self._spec.table
        actual = self.table_columns()

        if not actual:
            raise TableNotFoundError(database=database, table=table)

        expected_names = self._spec.column_names
        missing = [name for name in expected_names if name not in actual]
        if missing:
            raise ColumnMismatchError(
                database=database,
                table=table,
                column=missing[0],
                detail=(
                    f"expected column is missing from the database "
                    f"(missing: {', '.join(missing)})"
                ),
            )

        unexpected = [name for name in actual if name not in expected_names]
        if unexpected:
            raise ColumnMismatchError(
                database=database,
                table=table,
                column=unexpected[0],
                detail=(
                    "unexpected column would be silently discarded by the loader "
                    f"(unexpected: {', '.join(unexpected)})"
                ),
            )

        for column in self._spec.columns:
            declared = actual[column.name]
            affinity = sqlite_affinity(declared)
            if affinity not in column.affinity:
                allowed = ", ".join(sorted(column.affinity))
                raise ColumnMismatchError(
                    database=database,
                    table=table,
                    column=column.name,
                    detail=(
                        f"declared type {declared!r} has {affinity} affinity; "
                        f"expected one of: {allowed}"
                    ),
                )

        self._columns = actual

    # ------------------------------------------------------------------
    # reading
    # ------------------------------------------------------------------

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        """Run one read-only query and return all rows."""
        connection = self._require_connection()
        return connection.execute(sql, params).fetchall()

    def query_one(
        self, sql: str, params: tuple[object, ...] = ()
    ) -> sqlite3.Row:
        """Run a query that must return exactly one row."""
        rows = self.query(sql, params)
        if len(rows) != 1:
            raise UnexpectedRowCountError(query=sql, expected=1, actual=len(rows))
        return rows[0]

    def read_all(self) -> tuple[sqlite3.Row, ...]:
        """Return every row of the expected table in its natural order."""
        quoted = self._spec.table.replace('"', '""')
        return tuple(self.query(f'SELECT * FROM "{quoted}"'))

    def _require_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise DataLayerError(
                f"database {self._path.name!r} is closed; cannot run a query"
            )
        return self._connection

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Close the connection. Safe to call more than once."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:
        state = "open" if self._connection is not None else "closed"
        return (
            f"Database(path={str(self._path)!r}, table={self._spec.table!r}, "
            f"{state})"
        )
