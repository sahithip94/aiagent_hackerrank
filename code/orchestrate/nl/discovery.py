
"""Deterministic campaign and context discovery before the Gemini call.

Given free text such as::

    IKEA wants to spend $500 in New York. Find the best-performing ads,
    preserve the existing rejection-rate requirements and recommend a
    creative strategy.

this module answers, without any model call:

* which campaign the text names (brand -> campaign, unique in the dataset),
* which markets of that campaign the text asks for,
* the objectives, success events and guardrails available in that campaign,
* which case (if any) is a safe reference.

It never invents a brand alias, a location, a cap or a campaign constraint.
When the match is not unique it returns a concise clarification question and
the caller must not call the model.

Source separation
-----------------
Every lookup uses exactly one request source (``scored`` or ``sample``). A
case that belongs to the other source is reported, never mixed in.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from orchestrate.data.models import CaseScope, MarketingRequest
from orchestrate.data.store import DatasetStore

# Tokens that carry no location identity on their own. A token-subset match
# must contain at least one token outside this set.
_LOCATION_STOP_WORDS = frozenset(
    {
        "new",
        "greater",
        "city",
        "area",
        "the",
        "of",
        "and",
        "north",
        "south",
        "east",
        "west",
        "coast",
        "eastern",
        "western",
        "pacific",
        "midwest",
        "northeast",
        "designated",
        "us",
    }
)

_GENERIC_METRIC_TOKENS = frozenset(
    {"rate", "metric", "limit", "pct", "percentage", "per", "the", "a", "of", "and"}
)

_OBJECTIVE_HINTS = (
    ("cost_per_outcome", re.compile(r"cost[\s-]per[\s-]outcome|cheapest|lowest cost", re.I)),
    ("net_value", re.compile(r"net value|contribution", re.I)),
    (
        "max_confirmed_outcomes",
        re.compile(r"maximi[sz]e|most (?:confirmed )?outcomes|confirmed outcomes", re.I),
    ),
)

_CAMPAIGN_ID = re.compile(r"\bcampaign_\d+\b", re.I)
_CASE_ID = re.compile(r"\bcase_\d+\b", re.I)
_DATE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_CONTINUATION_CUE = re.compile(
    r"\b(same campaign|same client|same brand|keep the campaign|"
    r"still the same campaign|what about|how about|try|consider|target|"
    r"rather than|instead)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class CampaignMatch:
    """One brand mention that resolved to a campaign."""

    campaign_id: str
    matched_text: str
    brands: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    """What discovery could establish from the user text."""

    campaign_id: str | None
    campaign_brand: str | None
    campaign_matches: tuple[CampaignMatch, ...]
    case_id: str | None
    candidate_case_ids: tuple[str, ...]
    requested_locations: tuple[str, ...]
    locations: tuple[str, ...]
    unresolved_locations: tuple[str, ...]
    objectives: tuple[str, ...]
    success_events: tuple[str, ...]
    guardrails: tuple[tuple[str, str, int], ...]
    clarification: str | None
    notes: tuple[str, ...]
    inherited_as_of: date | None = None
    inherited_objective: str | None = None
    inherited_success_event: str | None = None
    inherited_guardrail: tuple[str, str, int] | None = None
    source: str = "scored"

    @property
    def ok(self) -> bool:
        return self.clarification is None and self.case_id is not None


def _normalize(text: str) -> str:
    text = text.casefold().replace("\ufffd", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return text.strip()


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_normalize(text).split())


def _contains_sequence(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    for start in range(len(haystack) - len(needle) + 1):
        if haystack[start : start + len(needle)] == needle:
            return True
    return False


def _first_alnum(text: str) -> str:
    match = re.match(r"[A-Za-z0-9]+", text)
    return match.group(0) if match else ""


def _capitalized_occurrence(text: str, word: str) -> bool:
    """Whether ``word`` appears capitalised (common-word brand protection)."""
    return bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(word), text))


def _brand_catalog(store: DatasetStore) -> dict[str, tuple[str, frozenset[str]]]:
    """Normalized brand -> (display brand, campaign IDs)."""
    catalog: dict[str, tuple[str, set[str]]] = {}

    def add(brand: str, campaign_id: str) -> None:
        key = _normalize(brand)
        if not key:
            return
        display, owners = catalog.get(key, (brand, set()))
        owners.add(campaign_id)
        catalog[key] = (display, owners)

    for brief in store.briefs.values():
        add(brief.title.split("\u00b7")[0].strip(), brief.campaign_id)
    for ad in store.ads.all():
        add(ad.brand, ad.campaign_id)
    return {key: (display, frozenset(owners)) for key, (display, owners) in catalog.items()}


def _match_campaigns(text: str, store: DatasetStore) -> tuple[CampaignMatch, ...]:
    normalized = f" {_normalize(text)} "
    matches: dict[tuple[str, str], CampaignMatch] = {}
    for key, (display, campaign_ids) in sorted(
        _brand_catalog(store).items(), key=lambda item: -len(item[0])
    ):
        if not key or f" {key} " not in normalized:
            continue
        first = _first_alnum(display)
        if first and not _capitalized_occurrence(text, first):
            # A lower-case occurrence of a common word ("target audience") is
            # not treated as the brand.
            continue
        for campaign_id in sorted(campaign_ids):
            matches[(campaign_id, display)] = CampaignMatch(
                campaign_id=campaign_id, matched_text=display, brands=(display,)
            )
    return tuple(matches.values())


def _campaign_requests(
    store: DatasetStore, campaign_id: str, source: str
) -> tuple[MarketingRequest, ...]:
    repository = store.requests if source == "scored" else store.sample_requests
    if repository is None:
        return ()
    return repository.for_campaign(campaign_id)


def _campaign_scopes(
    store: DatasetStore, campaign_id: str, source: str
) -> tuple[CaseScope, ...]:
    return tuple(
        scope
        for request in _campaign_requests(store, campaign_id, source)
        for scope in store.scopes.for_case(request.case_id)
    )


def _location_keys(scope: CaseScope) -> set[str]:
    keys = {scope.country}
    if scope.region:
        keys.add(scope.region)
    return {key for key in keys if key}


def _location_match(
    name: str, text_tokens: tuple[str, ...], original_text: str
) -> str | None:
    """Return ``exact``, ``subset`` or ``None`` for one location name.

    Two-letter country codes ("US", "IN") are only matched when they appear
    capitalised in the original text, so the preposition "in" is not India.
    """
    name_tokens = _tokens(name)
    if not name_tokens:
        return None
    if len(name) <= 2 and not _capitalized_occurrence(original_text, name):
        return None
    if _contains_sequence(text_tokens, name_tokens):
        return "exact"
    common = set(name_tokens) & set(text_tokens)
    if common - _LOCATION_STOP_WORDS or len(common) >= 2:
        return "subset"
    return None


def _campaign_brand(store: DatasetStore, campaign_id: str) -> str | None:
    brief = store.briefs.get(campaign_id)
    if brief is not None:
        brand = brief.title.split("\u00b7")[0].strip()
        if brand:
            return brand
    return None


def _resolve_locations(
    text: str,
    store: DatasetStore,
    campaign_id: str,
    source: str,
) -> tuple[tuple[str, ...], tuple[str, ...], str | None, tuple[str, ...]]:
    """Return canonical locations, unresolved names, clarification and notes."""
    text_tokens = _tokens(text)
    scopes = _campaign_scopes(store, campaign_id, source)
    available: dict[str, list[CaseScope]] = defaultdict(list)
    for scope in scopes:
        for key in _location_keys(scope):
            available[key].append(scope)

    matched: list[tuple[str, str]] = []
    for name in available:
        how = _location_match(name, text_tokens, text)
        if how is not None:
            matched.append((name, how))

    if not matched:
        # A known market from another campaign is "unavailable", not unknown.
        global_names = {
            key
            for scope in store.scopes.all()
            for key in _location_keys(scope)
        }
        elsewhere = sorted(
            name
            for name in global_names
            if _location_match(name, text_tokens, text) == "exact"
        )
        if elsewhere:
            allowed = sorted(
                {
                    scope.region or scope.country
                    for items in available.values()
                    for scope in items
                    if scope.eligible
                }
            )
            return (
                (),
                tuple(elsewhere),
                f"{', '.join(elsewhere)} is not available for this campaign. "
                f"Its eligible markets are {', '.join(allowed)}. Which market should I use?",
                (),
            )
        return (), (), None, ()

    names = {name for name, _ in matched}
    if len(names) > 1:
        return (
            (),
            tuple(sorted(names)),
            f"{', '.join(sorted(names))} match more than one market. "
            "Which one did you mean?",
            (),
        )

    name, how = matched[0]
    items = available[name]
    if not any(scope.eligible for scope in items):
        allowed = sorted(
            {
                scope.region or scope.country
                for rows in available.values()
                for scope in rows
                if scope.eligible
            }
        )
        return (
            (),
            (name,),
            f"{name} has no eligible placement for this campaign. "
            f"Eligible markets: {', '.join(allowed)}. Which market should I use?",
            (),
        )
    notes = ()
    if how == "subset":
        notes = (f"location {name!r} matched by token subset",)
    return (name,), (), None, notes


def _guardrail_hints(
    text_tokens: tuple[str, ...], guardrails: tuple[tuple[str, str, int], ...]
) -> tuple[tuple[str, str, int], ...]:
    matched = []
    for metric, operator, limit in guardrails:
        metric_tokens = set(metric.lower().split("_")) - _GENERIC_METRIC_TOKENS
        if metric_tokens & set(text_tokens):
            matched.append((metric, operator, limit))
    return tuple(matched)


def discover_context(
    user_text: str,
    store: DatasetStore,
    *,
    source: str = "scored",
    campaign_hint: str | None = None,
    location_hint: str | None = None,
) -> DiscoveryResult:
    """Resolve campaign, market and reference case from free text.

    ``campaign_hint`` is used only when the text names no campaign and asks
    to continue the same campaign or move it to another market. It carries
    the campaign identity only.

    ``location_hint`` is used only when the caller has explicitly established
    that the user wants to retain the previous market. An explicitly named
    market in the new text always takes priority. Neither hint carries budget
    or guardrails into the new request.
    """
    if source not in ("scored", "sample"):
        raise ValueError(f"unknown source {source!r}")
    notes: list[str] = []

    explicit_campaigns = {
        match.lower() for match in _CAMPAIGN_ID.findall(user_text)
    }
    explicit_cases = {match.lower() for match in _CASE_ID.findall(user_text)}
    brand_matches = _match_campaigns(user_text, store)

    campaign_ids = set(explicit_campaigns)
    campaign_ids |= {match.campaign_id for match in brand_matches}
    if (
        not campaign_ids
        and campaign_hint
        and campaign_hint in store.briefs
        and _CONTINUATION_CUE.search(user_text)
    ):
        campaign_ids.add(campaign_hint)
        notes.append(
            f"campaign {campaign_hint} reused because the request asks for "
            "the same campaign"
        )

    for case_id in sorted(explicit_cases):
        located = store.requests.find(case_id) or (
            store.sample_requests.find(case_id) if store.sample_requests else None
        )
        if located is None:
            return DiscoveryResult(
                campaign_id=None,
                campaign_brand=None,
                campaign_matches=brand_matches,
                case_id=None,
                candidate_case_ids=(),
                requested_locations=(),
                locations=(),
                unresolved_locations=(),
                objectives=(),
                success_events=(),
                guardrails=(),
                clarification=f"{case_id} is not a known case ID.",
                notes=(),
                source=source,
            )
        in_source = (
            store.requests.find(case_id) is not None
            if source == "scored"
            else store.sample_requests is not None
            and store.sample_requests.find(case_id) is not None
        )
        if not in_source:
            other = "sample" if source == "scored" else "scored"
            return DiscoveryResult(
                campaign_id=None,
                campaign_brand=None,
                campaign_matches=brand_matches,
                case_id=None,
                candidate_case_ids=(),
                requested_locations=(),
                locations=(),
                unresolved_locations=(),
                objectives=(),
                success_events=(),
                guardrails=(),
                clarification=(
                    f"{case_id} belongs to the {other} requests, not the {source} ones. "
                    f"Rerun with --source {other} to use it."
                ),
                notes=(),
                source=source,
            )
        campaign_ids.add(located.campaign_id)

    if not campaign_ids:
        return DiscoveryResult(
            campaign_id=None,
            campaign_brand=None,
            campaign_matches=brand_matches,
            case_id=None,
            candidate_case_ids=(),
            requested_locations=(),
            locations=(),
            unresolved_locations=(),
            objectives=(),
            success_events=(),
            guardrails=(),
            clarification=(
                "I could not match a campaign in your request. "
                "Please name a brand or campaign ID."
            ),
            notes=(),
            source=source,
        )

    if len(campaign_ids) > 1:
        labels = ", ".join(
            f"{_campaign_brand(store, campaign_id) or campaign_id} ({campaign_id})"
            for campaign_id in sorted(campaign_ids)
        )
        return DiscoveryResult(
            campaign_id=None,
            campaign_brand=None,
            campaign_matches=brand_matches,
            case_id=None,
            candidate_case_ids=(),
            requested_locations=(),
            locations=(),
            unresolved_locations=(),
            objectives=(),
            success_events=(),
            guardrails=(),
            clarification=f"I found more than one campaign: {labels}. Which one did you mean?",
            notes=(),
            source=source,
        )

    campaign_id = campaign_ids.pop()
    cases = _campaign_requests(store, campaign_id, source)
    if not cases:
        return DiscoveryResult(
            campaign_id=campaign_id,
            campaign_brand=_campaign_brand(store, campaign_id),
            campaign_matches=brand_matches,
            case_id=None,
            candidate_case_ids=(),
            requested_locations=(),
            locations=(),
            unresolved_locations=(),
            objectives=(),
            success_events=(),
            guardrails=(),
            clarification=f"{campaign_id} has no requests in the {source} source.",
            notes=(),
            source=source,
        )

    objectives = tuple(sorted({case.objective for case in cases}))
    events = tuple(sorted({case.success_event for case in cases}))
    guardrails = tuple(
        sorted(
            {
                (case.secondary_metric, case.secondary_operator, case.secondary_limit_pct)
                for case in cases
            }
        )
    )

    # --- locations -------------------------------------------------------
    requested_locations: tuple[str, ...] = ()
    locations, unresolved, location_clarification, location_notes = _resolve_locations(
        user_text, store, campaign_id, source
    )
    notes.extend(location_notes)

    # An explicitly requested market always wins. Inherit the previous
    # market only when the caller explicitly detected "same market".
    if not locations and not location_clarification and location_hint:
        eligible_locations = {
            key
            for scope in _campaign_scopes(store, campaign_id, source)
            if scope.eligible
            for key in _location_keys(scope)
        }
        if location_hint in eligible_locations:
            locations = (location_hint,)
            notes.append(
                f"market {location_hint!r} retained from the previous turn"
            )

    if location_clarification:
        return DiscoveryResult(
            campaign_id=campaign_id,
            campaign_brand=_campaign_brand(store, campaign_id),
            campaign_matches=brand_matches,
            case_id=None,
            candidate_case_ids=tuple(case.case_id for case in cases),
            requested_locations=requested_locations,
            locations=(),
            unresolved_locations=unresolved,
            objectives=objectives,
            success_events=events,
            guardrails=guardrails,
            clarification=location_clarification,
            notes=tuple(notes),
            source=source,
        )
    if locations:
        requested_locations = locations

    # --- objective hint --------------------------------------------------
    text_tokens = _tokens(user_text)
    objective_filter = None
    for objective, pattern in _OBJECTIVE_HINTS:
        if pattern.search(user_text):
            if objective in objectives:
                objective_filter = objective
                notes.append(f"objective {objective!r} taken from the request")
            else:
                return DiscoveryResult(
                    campaign_id=campaign_id,
                    campaign_brand=_campaign_brand(store, campaign_id),
                    campaign_matches=brand_matches,
                    case_id=None,
                    candidate_case_ids=tuple(case.case_id for case in cases),
                    requested_locations=requested_locations,
                    locations=locations,
                    unresolved_locations=(),
                    objectives=objectives,
                    success_events=events,
                    guardrails=guardrails,
                    clarification=(
                        f"This campaign does not offer {objective!r}. "
                        f"Available objectives: {', '.join(objectives)}. "
                        "Which one should I use?"
                    ),
                    notes=tuple(notes),
                    source=source,
                )
            break

    # --- guardrail hint --------------------------------------------------
    # A hint narrows the candidates; it never asks the user to choose between
    # historical cases. The selected case's exact requirement is disclosed.
    guardrail_metrics: set[str] = set()
    hinted = _guardrail_hints(text_tokens, guardrails)
    if hinted:
        guardrail_metrics = {metric for metric, _, _ in hinted}
        notes.append(
            "guardrail hint matched: " + ", ".join(sorted(guardrail_metrics))
        )

    # --- case filtering --------------------------------------------------
    normalized_text = _normalize(user_text)
    event_filter = {
        event
        for event in events
        if event in normalized_text or event.replace("_", " ") in normalized_text
    }
    if event_filter:
        notes.append("success event hint matched: " + ", ".join(sorted(event_filter)))
    requested_dates = set(_DATE.findall(user_text))
    if requested_dates:
        notes.append("date filter: " + ", ".join(sorted(requested_dates)))

    candidates = cases
    if explicit_cases:
        candidates = tuple(
            case for case in candidates if case.case_id in explicit_cases
        )
    if locations:
        candidates = tuple(
            case
            for case in candidates
            if any(
                scope.eligible
                and any(key in locations for key in _location_keys(scope))
                for scope in store.scopes.for_case(case.case_id)
            )
        )
    if objective_filter is not None:
        candidates = tuple(
            case for case in candidates if case.objective == objective_filter
        )
    if guardrail_metrics:
        candidates = tuple(
            case
            for case in candidates
            if case.secondary_metric in guardrail_metrics
        )
    if event_filter:
        candidates = tuple(
            case for case in candidates if case.success_event in event_filter
        )
    if requested_dates:
        candidates = tuple(
            case
            for case in candidates
            if case.as_of.isoformat() in requested_dates
        )

    ordered = tuple(
        sorted(
            candidates,
            key=lambda case: (-case.as_of.toordinal(), case.case_id),
        )
    )
    candidate_ids = tuple(case.case_id for case in ordered)
    if not ordered:
        return DiscoveryResult(
            campaign_id=campaign_id,
            campaign_brand=_campaign_brand(store, campaign_id),
            campaign_matches=brand_matches,
            case_id=None,
            candidate_case_ids=(),
            requested_locations=requested_locations,
            locations=locations,
            unresolved_locations=(),
            objectives=objectives,
            success_events=events,
            guardrails=guardrails,
            clarification=(
                "No case matches those restrictions. "
                f"Markets: {', '.join(sorted({s.region or s.country for s in _campaign_scopes(store, campaign_id, source) if s.eligible}))}. "
                f"Objectives: {', '.join(objectives)}."
            ),
            notes=tuple(notes),
            source=source,
        )

    selected = ordered[0]
    notes.append(
        f"selected latest compatible case: {selected.case_id} "
        f"(as_of {selected.as_of.isoformat()})"
    )
    if len(ordered) > 1 and ordered[1].as_of == selected.as_of:
        notes.append("as_of tie broken by case_id ascending")
    return DiscoveryResult(
        campaign_id=campaign_id,
        campaign_brand=_campaign_brand(store, campaign_id),
        campaign_matches=brand_matches,
        case_id=selected.case_id,
        candidate_case_ids=candidate_ids,
        requested_locations=requested_locations,
        locations=locations,
        unresolved_locations=(),
        objectives=objectives,
        success_events=events,
        guardrails=guardrails,
        clarification=None,
        notes=tuple(notes),
        inherited_as_of=selected.as_of,
        inherited_objective=selected.objective,
        inherited_success_event=selected.success_event,
        inherited_guardrail=(
            selected.secondary_metric,
            selected.secondary_operator,
            selected.secondary_limit_pct,
        ),
        source=source,
    )


def render_context(result: DiscoveryResult) -> str:
    """A short resolved-context block to prepend to the Gemini input.

    This is internal model input, so it names the selected reference case. The
    user-facing summary is :func:`render_assumptions`.
    """
    if result.case_id is None or result.campaign_id is None:
        raise ValueError("render_context needs a resolved campaign and case")
    lines = [
        "Resolved context (use these exact values; do not invent others):",
        f"- Campaign: {result.campaign_id}"
        + (f" ({result.campaign_brand})" if result.campaign_brand else ""),
        f"- Reference case: {result.case_id}",
    ]
    if result.locations:
        lines.append(f"- Locations: {', '.join(result.locations)}")
    if result.inherited_as_of is not None:
        lines.append(f"- Reporting cutoff: {result.inherited_as_of.isoformat()}")
    if result.inherited_objective is not None:
        lines.append(f"- Objective: {result.inherited_objective}")
    if result.inherited_success_event is not None:
        lines.append(f"- Success event: {result.inherited_success_event}")
    if result.inherited_guardrail is not None:
        metric, operator, limit = result.inherited_guardrail
        lines.append(f"- Guardrail: {metric} {operator} {limit}%")
    return "\n".join(lines)


def render_assumptions(result: DiscoveryResult) -> str:
    """A user-facing summary without case, scope or delivery IDs."""
    if result.clarification is not None:
        return result.clarification
    brand = result.campaign_brand or "the campaign"
    parts: list[str] = []
    if result.locations:
        parts.append(f"market {', '.join(result.locations)}")
    if result.inherited_as_of is not None:
        parts.append(f"reporting cutoff {result.inherited_as_of.isoformat()}")
    if result.inherited_objective is not None:
        parts.append(f"objective {result.inherited_objective}")
    if result.inherited_guardrail is not None:
        metric, operator, limit = result.inherited_guardrail
        parts.append(f"inherited guardrail {metric} {operator} {limit}%")
    detail = "; ".join(parts)
    return (
        f"I selected the most recent compatible {brand} case"
        + (f" for {detail}" if detail else "")
        + "."
    )
