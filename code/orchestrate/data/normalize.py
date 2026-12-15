"""Convert raw CSV and SQLite values into explicit Python types.

Why this module exists
----------------------
CSV files hand back strings. SQLite hands back strings, ints, floats, or
``None`` depending on the column. If every loader did its own conversion, the
same value could be interpreted differently in two places.

This module is the only place where a raw value becomes a Python value. The
rules are strict on purpose:

* An empty string becomes ``None`` only where a value is allowed to be absent.
* A value that cannot be parsed raises :class:`DataFormatError` with the file,
  row, column, and raw value. Nothing is skipped or guessed.
* Money is converted to :class:`decimal.Decimal`, never kept as ``float``.

Conventions
-----------
* Text is preserved verbatim, including surrounding whitespace. Only ``""``
  is treated as "no value".
* Numeric and date strings are stripped of surrounding whitespace before
  parsing, because that whitespace is formatting, not data.
* ``bool`` inputs are rejected for numeric fields even though Python treats
  ``bool`` as a subclass of ``int``.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from orchestrate.data.errors import DataFormatError

_INT_PATTERN = re.compile(r"[+-]?\d+")
_MONEY_PATTERN = re.compile(r"[+-]?\d+(?:\.\d+)?")
_DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")


def optional_text(
    value: object,
    *,
    source: str,
    column: str,
    row: int | str | None = None,
) -> str | None:
    """Return text or ``None``.

    ``None`` and ``""`` mean "no value". Any non-text, non-null value is an
    error rather than being stringified, because that would hide a type change
    in the source.
    """
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected text or empty",
        )
    return value


def required_text(
    value: object,
    *,
    source: str,
    column: str,
    row: int | str | None = None,
) -> str:
    """Return text that must be present and must not be whitespace only."""
    text = optional_text(value, source=source, column=column, row=row)
    if text is None or text.strip() == "":
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected non-empty text",
        )
    return text


def parse_int(
    value: object,
    *,
    source: str,
    column: str,
    row: int | str | None = None,
    nullable: bool = False,
    minimum: int | None = None,
) -> int | None:
    """Return an integer.

    Accepts ``int`` or a string of digits (with an optional sign). Rejects
    floats, booleans, thousands separators, decimal points, and anything else,
    so a value like ``"1.5"`` never becomes ``1`` by accident.
    """
    if value is None or value == "":
        if nullable:
            return None
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected an integer, value is missing",
        )
    if isinstance(value, bool):
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected an integer, got a boolean",
        )
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if text == "":
            if nullable:
                return None
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected an integer, value is blank",
            )
        if not _INT_PATTERN.fullmatch(text):
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected an integer",
            )
        parsed = int(text)
    else:
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected an integer",
        )
    if minimum is not None and parsed < minimum:
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason=f"expected an integer >= {minimum}",
        )
    return parsed


def parse_integral(
    value: object,
    *,
    source: str,
    column: str,
    row: int | str | None = None,
    nullable: bool = False,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    """Return a whole number that may be written with a zero fraction.

    The sample request file writes ``10`` as ``10.0`` because the column passed
    through a float formatter. That is the same quantity, so it is accepted;
    ``10.5`` is not, because silently truncating a threshold would change the
    rule the client stated.

    Floats are accepted only when exactly integral (``10.0``), never rounded.
    """
    if value is None or value == "":
        if nullable:
            return None
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected a whole number, value is missing",
        )
    if isinstance(value, bool):
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected a whole number, got a boolean",
        )
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected a whole number, got a fraction",
            )
        parsed = int(value)
    elif isinstance(value, Decimal):
        if value != value.to_integral_value():
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected a whole number, got a fraction",
            )
        parsed = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not _MONEY_PATTERN.fullmatch(text):
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected a whole number",
            )
        amount = Decimal(text)
        if amount != amount.to_integral_value():
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected a whole number, got a fraction",
            )
        parsed = int(amount)
    else:
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected a whole number",
        )
    if minimum is not None and parsed < minimum:
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason=f"expected a whole number >= {minimum}",
        )
    if maximum is not None and parsed > maximum:
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason=f"expected a whole number <= {maximum}",
        )
    return parsed


def parse_flag(
    value: object,
    *,
    source: str,
    column: str,
    row: int | str | None = None,
    nullable: bool = False,
) -> bool | None:
    """Return a boolean read from SQLite's 0/1 convention.

    Only ``0`` and ``1`` (as ints or strings) are accepted. Words such as
    ``"true"`` are rejected so an unexpected encoding is never guessed.
    """
    if value is None or value == "":
        if nullable:
            return None
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected flag 0 or 1, value is missing",
        )
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip()
        if text in ("0", "1"):
            return text == "1"
    raise DataFormatError(
        source=source,
        column=column,
        row=row,
        value=value,
        reason="expected flag 0 or 1",
    )


def parse_money(
    value: object,
    *,
    source: str,
    column: str,
    row: int | str | None = None,
    nullable: bool = False,
    minimum: Decimal | None = None,
) -> Decimal | None:
    """Return a monetary amount as :class:`~decimal.Decimal`.

    SQLite stores ``REAL`` columns as binary floats. We recover the decimal
    value with ``Decimal(str(value))``, which uses the shortest representation
    that round-trips to the same float (for example ``4187.54``). This is the
    only float conversion in the layer, and it happens here, once.

    Strings must be plain decimal numbers: no currency symbols, no thousands
    separators, no exponent notation. Money is never rounded here.
    """
    if value is None or value == "":
        if nullable:
            return None
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected a money amount, value is missing",
        )
    if isinstance(value, bool):
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected a money amount, got a boolean",
        )
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, int):
        parsed = Decimal(value)
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected a finite money amount",
            )
        parsed = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip()
        if not _MONEY_PATTERN.fullmatch(text):
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected a plain decimal money amount",
            )
        try:
            parsed = Decimal(text)
        except InvalidOperation as exc:  # pragma: no cover - guarded by regex
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected a plain decimal money amount",
            ) from exc
    else:
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected a money amount",
        )
    if minimum is not None and parsed < minimum:
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason=f"expected a money amount >= {minimum}",
        )
    return parsed


def parse_date(
    value: object,
    *,
    source: str,
    column: str,
    row: int | str | None = None,
    nullable: bool = False,
) -> date | None:
    """Return a :class:`datetime.date`.

    Only the ISO form ``YYYY-MM-DD`` is accepted. A ``datetime`` is rejected
    because storing it would silently drop the time component and make
    same-day comparisons ambiguous.
    """
    if value is None or value == "":
        if nullable:
            return None
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected a date, value is missing",
        )
    if isinstance(value, datetime):
        raise DataFormatError(
            source=source,
            column=column,
            row=row,
            value=value,
            reason="expected an ISO date, got a datetime",
        )
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not _DATE_PATTERN.fullmatch(text):
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected an ISO date (YYYY-MM-DD)",
            )
        try:
            return date.fromisoformat(text)
        except ValueError as exc:
            raise DataFormatError(
                source=source,
                column=column,
                row=row,
                value=value,
                reason="expected a valid calendar date",
            ) from exc
    raise DataFormatError(
        source=source,
        column=column,
        row=row,
        value=value,
        reason="expected an ISO date (YYYY-MM-DD)",
    )
