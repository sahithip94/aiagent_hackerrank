"""Tests for the strict value converters.

The point of these tests is the boundary: a value either converts exactly or
raises with enough context to find it. Nothing is silently guessed.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import date, datetime
from decimal import Decimal

import pytest

from orchestrate.data.errors import DataFormatError
from orchestrate.data.models import CaseScope, MarketingRequest
from orchestrate.data.normalize import (
    optional_text,
    parse_date,
    parse_flag,
    parse_integral,
    parse_int,
    parse_money,
    required_text,
)

KNOWN = {"source": "fixture.csv", "column": "col", "row": 7}


# --------------------------------------------------------------------------
# text
# --------------------------------------------------------------------------


def test_optional_text_keeps_text_verbatim() -> None:
    assert optional_text("  padded  ", **KNOWN) == "  padded  "


@pytest.mark.parametrize("value", [None, ""])
def test_optional_text_maps_missing_to_none(value: object) -> None:
    assert optional_text(value, **KNOWN) is None


def test_optional_text_rejects_non_text() -> None:
    with pytest.raises(DataFormatError) as excinfo:
        optional_text(5, **KNOWN)
    assert excinfo.value.source == "fixture.csv"
    assert excinfo.value.column == "col"
    assert excinfo.value.row == 7


def test_required_text_rejects_whitespace_only() -> None:
    with pytest.raises(DataFormatError):
        required_text("   ", **KNOWN)


# --------------------------------------------------------------------------
# integers and flags
# --------------------------------------------------------------------------


@pytest.mark.parametrize("value,expected", [(5, 5), ("5", 5), ("+5", 5), ("-3", -3)])
def test_parse_int_accepts_integers(value: object, expected: int) -> None:
    assert parse_int(value, **KNOWN) == expected


def test_parse_int_is_nullable() -> None:
    assert parse_int(None, nullable=True, **KNOWN) is None
    assert parse_int("", nullable=True, **KNOWN) is None


@pytest.mark.parametrize("value", ["1.5", "1,000", "1e3", "5.0"])
def test_parse_int_rejects_non_integers(value: object) -> None:
    with pytest.raises(DataFormatError):
        parse_int(value, **KNOWN)


def test_parse_int_rejects_boolean_and_float() -> None:
    with pytest.raises(DataFormatError):
        parse_int(True, **KNOWN)
    with pytest.raises(DataFormatError):
        parse_int(2.0, **KNOWN)


def test_parse_int_applies_minimum() -> None:
    with pytest.raises(DataFormatError):
        parse_int(-1, minimum=0, **KNOWN)


def test_parse_flag_accepts_sqlite_convention() -> None:
    assert parse_flag(0, **KNOWN) is False
    assert parse_flag(1, **KNOWN) is True
    assert parse_flag("0", **KNOWN) is False
    assert parse_flag("1", **KNOWN) is True


@pytest.mark.parametrize("value", ["true", "yes", 2, -1])
def test_parse_flag_rejects_other_encodings(value: object) -> None:
    with pytest.raises(DataFormatError):
        parse_flag(value, **KNOWN)


def test_parse_flag_can_be_nullable() -> None:
    assert parse_flag(None, nullable=True, **KNOWN) is None


# --------------------------------------------------------------------------
# whole numbers written with a zero fraction
# --------------------------------------------------------------------------


@pytest.mark.parametrize("value,expected", [("10", 10), ("10.0", 10), (10, 10), (10.0, 10)])
def test_parse_integral_accepts_zero_fraction(value: object, expected: int) -> None:
    assert parse_integral(value, **KNOWN) == expected


@pytest.mark.parametrize("value", ["10.5", 10.5, "10,0", "abc", float("nan")])
def test_parse_integral_rejects_true_fractions(value: object) -> None:
    with pytest.raises(DataFormatError):
        parse_integral(value, **KNOWN)


def test_parse_integral_bounds_and_nullability() -> None:
    assert parse_integral(None, nullable=True, **KNOWN) is None
    with pytest.raises(DataFormatError):
        parse_integral(101, maximum=100, **KNOWN)
    with pytest.raises(DataFormatError):
        parse_integral(-1, minimum=0, **KNOWN)


# --------------------------------------------------------------------------
# money
# --------------------------------------------------------------------------


def test_parse_money_returns_decimal() -> None:
    result = parse_money("55.00", **KNOWN)
    assert isinstance(result, Decimal)
    assert result == Decimal("55.00")


def test_parse_money_recovers_decimal_from_sqlite_float() -> None:
    # SQLite REAL arrives as a binary float; the loader must not keep it.
    result = parse_money(4187.54, **KNOWN)
    assert isinstance(result, Decimal)
    assert result == Decimal("4187.54")
    assert not isinstance(result, float)


def test_parse_money_accepts_int_and_decimal() -> None:
    assert parse_money(120, **KNOWN) == Decimal("120")
    assert parse_money(Decimal("1.10"), **KNOWN) == Decimal("1.10")


@pytest.mark.parametrize("value", ["1,200", "$5", "1e3", "abc", ""])
def test_parse_money_rejects_unexpected_formats(value: object) -> None:
    with pytest.raises(DataFormatError):
        parse_money(value, **KNOWN)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_parse_money_rejects_non_finite(value: float) -> None:
    with pytest.raises(DataFormatError):
        parse_money(value, **KNOWN)


def test_parse_money_is_nullable_and_checked() -> None:
    assert parse_money(None, nullable=True, **KNOWN) is None
    with pytest.raises(DataFormatError):
        parse_money("-0.01", minimum=Decimal("0"), **KNOWN)


# --------------------------------------------------------------------------
# dates
# --------------------------------------------------------------------------


def test_parse_date_accepts_iso_text() -> None:
    assert parse_date("2026-01-13", **KNOWN) == date(2026, 1, 13)


def test_parse_date_accepts_date_object() -> None:
    value = date(2026, 1, 13)
    assert parse_date(value, **KNOWN) is value


@pytest.mark.parametrize(
    "value", ["2026-1-3", "13/01/2026", "2026-13-01", "2026-02-30", "20260113"]
)
def test_parse_date_rejects_non_iso_or_invalid(value: object) -> None:
    with pytest.raises(DataFormatError):
        parse_date(value, **KNOWN)


def test_parse_date_rejects_datetime() -> None:
    with pytest.raises(DataFormatError):
        parse_date(datetime(2026, 1, 13, 9, 0), **KNOWN)


def test_parse_date_is_nullable() -> None:
    assert parse_date(None, nullable=True, **KNOWN) is None


# --------------------------------------------------------------------------
# models
# --------------------------------------------------------------------------


def test_models_are_frozen_and_keep_decimal() -> None:
    request = MarketingRequest(
        case_id="case_01",
        campaign_id="campaign_01",
        question="q",
        as_of=date(2026, 1, 13),
        decision_deadline=date(2026, 1, 15),
        budget_usd=Decimal("171"),
        objective="cost_per_outcome",
        success_event="event",
        outcome_value_usd=None,
        incentive_cost_usd=None,
        secondary_metric="m",
        secondary_operator="<=",
        secondary_limit_pct=5,
    )
    assert isinstance(request.budget_usd, Decimal)
    with pytest.raises(FrozenInstanceError):
        request.budget_usd = Decimal("1")  # type: ignore[misc]


def test_peer_scope_keeps_null_eligibility() -> None:
    scope = CaseScope(
        scope_id="scope_99",
        case_id=None,
        country="IN",
        region=None,
        audience="peer audience",
        platform="Facebook",
        channel="facebook_feed",
        device=None,
        os=None,
        language=None,
        age_band=None,
        eligible=None,
        max_spend_usd=None,
    )
    assert scope.case_id is None
    assert scope.eligible is None
