"""In-memory indexes that make duplicate primary keys impossible to miss.

Why this module exists
----------------------
The dataset has no declared foreign keys and no indexes on columns such as
``scope_id``. Fetching related rows with repeated SQL would mean scanning the
same table many times and hand-writing joins that can fan out. Instead, each
table is read once and indexed in Python.

* :class:`IndexedTable` enforces a unique primary key. If two rows claim the
  same ID, loading fails immediately with :class:`DuplicateRecordError` instead
  of silently keeping one of them.
* :func:`group_by` builds one-to-many lookups (for example ``delivery_id`` to
  its reports) while preserving file order and keeping ``None`` as a real,
  inspectable group (used by peer scopes).

Indexes store references to the same immutable record objects, so indexing
does not duplicate data.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Generic, TypeVar

from orchestrate.data.errors import DuplicateRecordError, RecordNotFoundError

T = TypeVar("T")


class IndexedTable(Generic[T]):
    """A read-only collection of records addressed by one unique key."""

    def __init__(
        self,
        *,
        kind: str,
        pk_field: str,
        records: Iterable[T],
        source: str | None = None,
    ) -> None:
        self._kind = kind
        self._pk_field = pk_field
        self._by_key: dict[str, T] = {}
        self._order: list[str] = []

        for record in records:
            key = getattr(record, pk_field)
            if not isinstance(key, str) or not key:
                raise DuplicateRecordError(
                    kind=kind,
                    record_id=repr(key),
                    count=0,
                    source=source,
                )
            if key in self._by_key:
                raise DuplicateRecordError(
                    kind=kind, record_id=key, count=2, source=source
                )
            self._by_key[key] = record
            self._order.append(key)

    def get(self, record_id: str) -> T:
        """Return the record or raise :class:`RecordNotFoundError`."""
        try:
            return self._by_key[record_id]
        except KeyError:
            raise RecordNotFoundError(kind=self._kind, record_id=record_id) from None

    def find(self, record_id: str) -> T | None:
        """Return the record if present, otherwise ``None``."""
        return self._by_key.get(record_id)

    def all(self) -> tuple[T, ...]:
        """Return records in their original source order."""
        return tuple(self._by_key[key] for key in self._order)

    def ids(self) -> tuple[str, ...]:
        """Return every primary key, in source order."""
        return tuple(self._order)

    def __len__(self) -> int:
        return len(self._by_key)

    def __contains__(self, record_id: object) -> bool:
        return record_id in self._by_key

    def __iter__(self) -> Iterator[T]:
        return iter(self.all())


def group_by(
    records: Iterable[T],
    key: Callable[[T], str | None],
) -> Mapping[str | None, tuple[T, ...]]:
    """Group records by a key, preserving source order inside each group.

    ``None`` is kept as a normal key, not dropped. Peer scopes use a NULL
    ``case_id``; making that group visible is how the layer avoids silently
    hiding those rows.
    """
    groups: dict[str | None, list[T]] = {}
    for record in records:
        value = key(record)
        if value is not None and not isinstance(value, str):
            raise TypeError(
                f"group key must be text or None, got {type(value).__name__}"
            )
        groups.setdefault(value, []).append(record)
    return {name: tuple(members) for name, members in groups.items()}


def sorted_group_by(
    records: Iterable[T],
    key: Callable[[T], str | None],
    sort_key: Callable[[T], object],
) -> Mapping[str | None, tuple[T, ...]]:
    """Like :func:`group_by`, but sorts each group deterministically."""
    groups = group_by(records, key)
    return {
        name: tuple(sorted(members, key=sort_key))
        for name, members in groups.items()
    }
