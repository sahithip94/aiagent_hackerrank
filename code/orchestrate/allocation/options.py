"""Strict parser for the two fixed option-plan questions.

The template appears exactly twice (``case_293`` and ``case_442``) and is the
same in both, except for the extra per-market cap sentence in ``case_442``::

    Build tomorrow's Starbucks rollout ... with $120 available. ...
    Seattle video: spend $60 on ad_13 in Seattle for 12 qualifying orders
    from 20 installs with 3 expected uninstalls.
    Boston text: spend $60 on ad_12 in Boston for 8 qualifying orders from
    20 installs with 1 expected uninstall.
    Two-market bundle: spend $42 on Seattle ad_13 for 10 qualifying orders
    and $58 on Boston ad_12 for 7.
    The bundle projects 1 uninstall from 12 Seattle installs and 1 from 18
    Boston installs.
    Buy each option at most once. The bundle overlaps both standalone buys. ...
    Apply the 10% secondary limit ... [also a 12% uninstall cap ...]

Only this shape is accepted. A missing clause, a city that does not map to
exactly one eligible scope, or an ad that is not a client ad of the campaign
returns :class:`UnparsedOptionPlan` with a reason. The caller then leaves the
budget unallocated; it never guesses.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from orchestrate.data.models import CaseScope

_AMOUNT = r"[0-9][0-9,]*(?:\.[0-9]+)?"

_BUDGET = re.compile(r"with \$(?P<budget>" + _AMOUNT + r") available", re.I)
_STANDALONE = re.compile(
    r"(?P<label>[A-Za-z][A-Za-z ]*?)\s+(?P<kind>video|text):\s+spend\s+\$(?P<spend>"
    + _AMOUNT
    + r")\s+on\s+(?P<ad>ad_\d+)\s+in\s+(?P<city>[A-Za-z][A-Za-z ]*?)\s+for\s+"
    r"(?P<orders>\d+)\s+qualifying\s+orders\s+from\s+(?P<installs>\d+)\s+installs\s+"
    r"with\s+(?P<uninstalls>\d+)\s+expected\s+uninstalls?\.",
    re.I,
)
_BUNDLE = re.compile(
    r"Two-market bundle:\s+spend\s+\$(?P<spend1>"
    + _AMOUNT
    + r")\s+on\s+(?P<city1>[A-Za-z ]+?)\s+(?P<ad1>ad_\d+)\s+for\s+"
    r"(?P<orders1>\d+)\s+qualifying\s+orders\s+and\s+\$(?P<spend2>"
    + _AMOUNT
    + r")\s+on\s+(?P<city2>[A-Za-z ]+?)\s+(?P<ad2>ad_\d+)\s+for\s+"
    r"(?P<orders2>\d+)\.",
    re.I,
)
_BUNDLE_PROJECTION = re.compile(
    r"The bundle projects\s+(?P<un1>\d+)\s+uninstall\s+from\s+(?P<inst1>\d+)\s+"
    r"(?P<city1>[A-Za-z ]+?)\s+installs\s+and\s+(?P<un2>\d+)\s+from\s+"
    r"(?P<inst2>\d+)\s+(?P<city2>[A-Za-z ]+?)\s+installs\.",
    re.I,
)
_ROLLOUT_LIMIT = re.compile(r"Apply the (\d+)% secondary limit", re.I)
_MARKET_LIMIT = re.compile(r"also a (\d+)% uninstall cap in every funded market", re.I)


@dataclass(frozen=True, slots=True)
class OptionComponent:
    """One ad-market leg of an option."""

    city: str
    ad_id: str
    spend_usd: Decimal
    orders: int
    installs: int
    uninstalls: int


@dataclass(frozen=True, slots=True)
class BookingOption:
    """One bookable option; the bundle overlaps the standalone options."""

    name: str
    components: tuple[OptionComponent, ...]
    overlaps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OptionPlan:
    """A fully parsed option template."""

    budget_usd: Decimal
    rollout_limit_pct: int
    market_limit_pct: int | None
    options: tuple[BookingOption, ...]
    city_scopes: tuple[tuple[str, str], ...]

    def scope_for(self, city: str) -> str | None:
        for candidate, scope_id in self.city_scopes:
            if candidate.casefold() == city.casefold():
                return scope_id
        return None


@dataclass(frozen=True, slots=True)
class UnparsedOptionPlan:
    """An explicit parse failure. The caller must not allocate."""

    reason: str


def _money(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _city_scope(city: str, scopes: Iterable[CaseScope]) -> str | None:
    matches = [
        scope.scope_id
        for scope in scopes
        if (scope.region or "").strip().casefold() == city.strip().casefold()
    ]
    return matches[0] if len(matches) == 1 else None


def parse_option_plan(
    question: str,
    *,
    scopes: Iterable[CaseScope],
    client_ad_ids: frozenset[str],
    candidate_pairs: frozenset[tuple[str, str]],
) -> OptionPlan | UnparsedOptionPlan:
    """Parse the fixed-option template or return a reason why not."""
    scope_list = tuple(scopes)

    budget = _BUDGET.search(question)
    rollout = _ROLLOUT_LIMIT.search(question)
    if budget is None:
        return UnparsedOptionPlan("no '$N available' budget clause")
    if rollout is None:
        return UnparsedOptionPlan("no 'Apply the N% secondary limit' clause")
    market = _MARKET_LIMIT.search(question)

    standalone = list(_STANDALONE.finditer(question))
    bundle = _BUNDLE.search(question)
    projection = _BUNDLE_PROJECTION.search(question)
    if len(standalone) != 2:
        return UnparsedOptionPlan(
            f"expected 2 standalone options, found {len(standalone)}"
        )
    if bundle is None or projection is None:
        return UnparsedOptionPlan("bundle or bundle projection clause missing")

    cities: set[str] = set()
    city_scopes: dict[str, str] = {}
    for match in standalone:
        cities.add(match.group("city").strip())
    cities.add(bundle.group("city1").strip())
    cities.add(bundle.group("city2").strip())
    cities.add(projection.group("city1").strip())
    cities.add(projection.group("city2").strip())
    for city in sorted(cities):
        scope_id = _city_scope(city, scope_list)
        if scope_id is None:
            return UnparsedOptionPlan(
                f"city {city!r} does not map to exactly one eligible scope"
            )
        city_scopes[city] = scope_id

    def check(ad_id: str, city: str) -> str | None:
        if ad_id not in client_ad_ids:
            return f"{ad_id} is not a client ad of this campaign"
        if (ad_id, city_scopes[city]) not in candidate_pairs:
            return f"no candidate pair for {ad_id} in {city}"
        return None

    options: list[BookingOption] = []
    for match in standalone:
        city = match.group("city").strip()
        ad_id = match.group("ad")
        problem = check(ad_id, city)
        if problem:
            return UnparsedOptionPlan(problem)
        options.append(
            BookingOption(
                name=f"{city} {match.group('kind').lower()}",
                components=(
                    OptionComponent(
                        city=city,
                        ad_id=ad_id,
                        spend_usd=_money(match.group("spend")),
                        orders=int(match.group("orders")),
                        installs=int(match.group("installs")),
                        uninstalls=int(match.group("uninstalls")),
                    ),
                ),
            )
        )

    projection_by_city = {
        projection.group("city1").strip(): (
            int(projection.group("inst1")),
            int(projection.group("un1")),
        ),
        projection.group("city2").strip(): (
            int(projection.group("inst2")),
            int(projection.group("un2")),
        ),
    }
    bundle_components: list[OptionComponent] = []
    for spend_text, city, ad_id, orders in (
        (bundle.group("spend1"), bundle.group("city1").strip(), bundle.group("ad1"), bundle.group("orders1")),
        (bundle.group("spend2"), bundle.group("city2").strip(), bundle.group("ad2"), bundle.group("orders2")),
    ):
        problem = check(ad_id, city)
        if problem:
            return UnparsedOptionPlan(problem)
        if city not in projection_by_city:
            return UnparsedOptionPlan(f"no bundle projection for {city}")
        installs, uninstalls = projection_by_city[city]
        bundle_components.append(
            OptionComponent(
                city=city,
                ad_id=ad_id,
                spend_usd=_money(spend_text),
                orders=int(orders),
                installs=installs,
                uninstalls=uninstalls,
            )
        )
    bundle_name = "Two-market bundle"
    options.append(
        BookingOption(
            name=bundle_name,
            components=tuple(bundle_components),
            overlaps=tuple(option.name for option in options),
        )
    )

    return OptionPlan(
        budget_usd=_money(budget.group("budget")),
        rollout_limit_pct=int(rollout.group(1)),
        market_limit_pct=int(market.group(1)) if market else None,
        options=tuple(options),
        city_scopes=tuple(sorted(city_scopes.items())),
    )
