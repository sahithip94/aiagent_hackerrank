"""Exception types raised by the data-retrieval layer.

Think of this module as the error vocabulary of the layer. Every failure
inherits from :class:`DataLayerError`, so a caller can catch the whole layer
with one ``except DataLayerError``. Each subclass also keeps the raw context
(file, database, table, column, record ID) as attributes, so callers and tests
can inspect the problem without parsing a message string.

The messages are written for a human reading a terminal: they always name the
artifact that is wrong and quote the offending value.
"""

from __future__ import annotations

from pathlib import Path


def _preview(value: object, limit: int = 80) -> str:
    """Return a short, single-line representation of a value for messages."""
    text = repr(value)
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


class DataLayerError(Exception):
    """Base class for every failure raised by ``orchestrate.data``."""


class DatasetNotFoundError(DataLayerError):
    """The dataset directory, or a required file inside it, is missing.

    Raised by configuration checks and by loaders that are told to require a
    file. Optional files never raise this.
    """

    def __init__(self, path: str | Path, detail: str) -> None:
        self.path = str(path)
        self.detail = detail
        super().__init__(f"{self.path}: {detail}")


class DataFormatError(DataLayerError):
    """A cell or database value does not match the expected format.

    Attributes
    ----------
    source:
        Human-readable origin, e.g. ``"marketing_requests.csv"`` or
        ``"ad_limits.sqlite:ad_limits"``.
    column:
        Column being parsed, when known.
    value:
        The raw value that failed, so a caller can show it verbatim.
    row:
        CSV line number or record identifier, when known.
    reason:
        What was expected.
    """

    def __init__(
        self,
        *,
        source: str,
        value: object,
        reason: str,
        column: str | None = None,
        row: int | str | None = None,
    ) -> None:
        self.source = source
        self.column = column
        self.value = value
        self.row = row
        self.reason = reason
        where = source
        if row is not None:
            where += f" row {row}"
        if column is not None:
            where += f", column {column!r}"
        super().__init__(f"{where}: {reason}; got {_preview(value)}")


class SchemaMismatchError(DataLayerError):
    """A database does not match the schema the loader expects.

    Attributes
    ----------
    database:
        Database file name, e.g. ``"ad_limits.sqlite"``.
    table:
        Expected table name.
    column:
        Column involved, or ``None`` when the problem is the table itself.
    detail:
        Short explanation of the mismatch.
    """

    def __init__(
        self,
        *,
        database: str,
        table: str,
        detail: str,
        column: str | None = None,
    ) -> None:
        self.database = database
        self.table = table
        self.column = column
        self.detail = detail
        where = f"{database}: table {table!r}"
        if column is not None:
            where += f", column {column!r}"
        super().__init__(f"{where}: {detail}")


class TableNotFoundError(SchemaMismatchError):
    """The expected table is absent from a database."""

    def __init__(self, *, database: str, table: str) -> None:
        super().__init__(database=database, table=table, detail="table does not exist")


class ColumnMismatchError(SchemaMismatchError):
    """A column is missing, unexpected, or has an incompatible declared type."""


class RecordNotFoundError(DataLayerError):
    """A required record ID does not exist.

    This is deliberately different from "the ID is allowed to be absent":
    lookups named ``get_*`` must find a record and raise this error otherwise.
    Lookups named ``find_*`` return ``None`` instead.
    """

    def __init__(self, *, kind: str, record_id: str) -> None:
        self.kind = kind
        self.record_id = record_id
        super().__init__(f"{kind} {record_id!r} does not exist")


class DuplicateRecordError(DataLayerError):
    """Two rows claim the same primary key, or a lookup returned too many rows.

    The loader raises this while building an index, before any business logic
    can see the data, so a duplicate can never silently fan out a join.
    """

    def __init__(
        self,
        *,
        kind: str,
        record_id: str,
        count: int,
        source: str | None = None,
    ) -> None:
        self.kind = kind
        self.record_id = record_id
        self.count = count
        self.source = source
        where = f" in {source}" if source else ""
        super().__init__(
            f"{kind} {record_id!r} appears {count} times{where}; "
            "primary keys must be unique"
        )


class DataIntegrityError(DataLayerError):
    """A relationship between records is broken.

    Attributes
    ----------
    check:
        Short machine-friendly check name, e.g. ``"delivery_scope_missing"``.
    detail:
        Human-readable explanation, usually with example IDs.
    source_ids:
        IDs involved, so a report can point at the exact rows.
    """

    def __init__(
        self,
        *,
        check: str,
        detail: str,
        source_ids: tuple[str, ...] = (),
    ) -> None:
        self.check = check
        self.detail = detail
        self.source_ids = source_ids
        super().__init__(f"{check}: {detail}")


class UnsafeMediaPathError(DataLayerError):
    """A media path is absolute, traverses upward, or escapes the media root.

    This is a security boundary, not a formatting preference: a path is never
    silently rewritten into a "safe" one.
    """

    def __init__(self, *, raw_path: str, reason: str) -> None:
        self.raw_path = raw_path
        self.reason = reason
        super().__init__(f"unsafe media path {raw_path!r}: {reason}")


class UnexpectedRowCountError(DataLayerError):
    """A query that must return exactly one row returned zero or several."""

    def __init__(self, *, query: str, expected: int, actual: int) -> None:
        self.query = query
        self.expected = expected
        self.actual = actual
        preview = query if len(query) <= 100 else query[:97] + "..."
        super().__init__(
            f"expected {expected} row(s) from {preview!r}, got {actual}"
        )
