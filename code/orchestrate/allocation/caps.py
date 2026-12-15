"""Effective spend caps at the request cutoff.

Two cap systems apply to a pair:

* the ad-level history in ``ad_limits`` (per ``(scope_id, ad_id)``),
* the scope cap in ``case_scopes`` (shared by every ad on that scope).

The effective ad cap is the latest visible ad-limit row at ``as_of``. A row is
visible only when both ``effective_on`` and ``reported_on`` are at or before
the cutoff. ``None`` means "no limit from this cap"; zero means "no
allocation". ``remaining_capacity`` is a fulfilment capacity, not a spend cap,
and is never used here.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from orchestrate.data.models import AdLimit
from orchestrate.metrics.models import PairKey

from orchestrate.allocation.models import AdCapRow, CapSelection


def cap_selection(
    limits: Iterable[AdLimit],
    *,
    pair: PairKey,
    scope_cap_usd: Decimal | None,
    as_of: date,
) -> CapSelection:
    """Classify one pair's ad-limit history and return the effective caps.

    Every row is kept, with visibility and which row governed, so Stage 4C can
    cite the cap it used.
    """
    ordered = sorted(
        limits,
        key=lambda row: (row.effective_on, row.reported_on, row.limit_id),
    )
    visible = [
        row
        for row in ordered
        if row.effective_on <= as_of and row.reported_on <= as_of
    ]
    latest = (
        max(
            visible,
            key=lambda row: (row.effective_on, row.reported_on, row.limit_id),
        )
        if visible
        else None
    )
    rows = tuple(
        AdCapRow(
            limit_id=row.limit_id,
            max_spend_usd=row.max_spend_usd,
            effective_on=row.effective_on,
            reported_on=row.reported_on,
            visible=row.effective_on <= as_of and row.reported_on <= as_of,
            latest=latest is not None and row.limit_id == latest.limit_id,
        )
        for row in ordered
    )
    return CapSelection(
        pair=pair,
        ad_cap_usd=latest.max_spend_usd if latest is not None else None,
        scope_cap_usd=scope_cap_usd,
        rows=rows,
    )


def cap_note(selection: CapSelection) -> str | None:
    """Describe a history whose rows disagree, for the plan notes."""
    visible = [row for row in selection.rows if row.visible]
    if len(visible) < 2:
        return None
    values = {row.max_spend_usd for row in visible}
    if len(values) < 2:
        return None
    latest = next(row for row in visible if row.latest)
    return (
        f"{selection.pair.ad_id}/{selection.pair.scope_id}: "
        f"{len(visible)} visible ad-limit rows, latest {latest.limit_id} "
        f"= {latest.max_spend_usd} governs"
    )
