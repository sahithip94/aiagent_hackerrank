"""Unit tests for effective ad and scope caps at the cutoff."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from orchestrate.allocation.caps import cap_note, cap_selection
from orchestrate.data.models import AdLimit
from orchestrate.metrics.models import PairKey

PAIR = PairKey(ad_id="ad_1", scope_id="scope_1")


def limit(
    limit_id: str,
    *,
    max_spend: str | None = "100",
    effective: str = "2026-01-01",
    reported: str | None = None,
    reason: str = "Signed placement clearance.",
) -> AdLimit:
    return AdLimit(
        limit_id=limit_id,
        scope_id="scope_1",
        ad_id="ad_1",
        max_spend_usd=Decimal(max_spend) if max_spend is not None else None,
        remaining_capacity=None,
        effective_on=date.fromisoformat(effective),
        reported_on=date.fromisoformat(reported or effective),
        reason=reason,
    )


def test_latest_visible_row_governs():
    selection = cap_selection(
        (limit("old", max_spend="90", effective="2026-01-01"),
         limit("new", max_spend="60", effective="2026-01-05")),
        pair=PAIR,
        scope_cap_usd=Decimal("80"),
        as_of=date(2026, 1, 10),
    )
    assert selection.ad_cap_usd == Decimal("60")
    assert selection.scope_cap_usd == Decimal("80")
    assert [row.limit_id for row in selection.rows if row.latest] == ["new"]


def test_rows_after_cutoff_are_not_visible():
    selection = cap_selection(
        (limit("visible", max_spend="90", effective="2026-01-05"),
         limit("future", max_spend="10", effective="2026-01-20")),
        pair=PAIR,
        scope_cap_usd=None,
        as_of=date(2026, 1, 10),
    )
    assert selection.ad_cap_usd == Decimal("90")
    assert [row.limit_id for row in selection.rows if not row.visible] == ["future"]


def test_effective_date_after_cutoff_hides_a_reported_row():
    selection = cap_selection(
        (limit("later", max_spend="10", effective="2026-01-20", reported="2026-01-02"),),
        pair=PAIR,
        scope_cap_usd=None,
        as_of=date(2026, 1, 10),
    )
    assert selection.ad_cap_usd is None
    assert selection.rows[0].visible is False


def test_no_rows_means_no_ad_cap():
    selection = cap_selection((), pair=PAIR, scope_cap_usd=Decimal("50"), as_of=date(2026, 1, 10))
    assert selection.ad_cap_usd is None
    assert selection.scope_cap_usd == Decimal("50")
    assert selection.rows == ()


def test_null_amount_is_no_limit_and_zero_is_zero():
    assert cap_selection((limit("null", max_spend=None),), pair=PAIR, scope_cap_usd=None, as_of=date(2026, 1, 10)).ad_cap_usd is None
    assert cap_selection((limit("zero", max_spend="0"),), pair=PAIR, scope_cap_usd=None, as_of=date(2026, 1, 10)).ad_cap_usd == Decimal("0")


def test_cap_note_only_when_visible_rows_disagree():
    agreeing = cap_selection(
        (limit("a", max_spend="50", effective="2026-01-01"),
         limit("b", max_spend="50", effective="2026-01-05")),
        pair=PAIR, scope_cap_usd=None, as_of=date(2026, 1, 10),
    )
    assert cap_note(agreeing) is None
    disagreeing = cap_selection(
        (limit("a", max_spend="90", effective="2026-01-01"),
         limit("b", max_spend="50", effective="2026-01-05")),
        pair=PAIR, scope_cap_usd=None, as_of=date(2026, 1, 10),
    )
    note = cap_note(disagreeing)
    assert note is not None and "latest b = 50 governs" in note
