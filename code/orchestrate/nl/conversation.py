
"""Multi-turn conversation state for the experimental tester.

The interactive session keeps one :class:`ConversationState` between turns.
A message is routed by :func:`classify_message`:

* ``FOLLOW_UP`` - a question about the previous result. It is answered from the
  stored fact sheet; discovery, Gemini, the adapter and Stages 4A-4C are not
  called again.
* ``CHANGE_REQUEST`` - a new or modified decision. Discovery runs on the new
  text only; old budget, markets and guardrails are never carried over unless
  the user explicitly asks to retain the same market.
* ``AMBIGUOUS`` - the message could be either. The tester asks one question
  and keeps the previous state.

State is cleared after any failed turn so stale context can never answer a
later message.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from orchestrate.allocation.models import AllocationPlan
from orchestrate.data.bundle import CaseBundle
from orchestrate.metrics.models import CaseMetrics
from orchestrate.plan.models import FinalRow

from orchestrate.nl.discovery import (
    DiscoveryResult,
    _location_match,
    _match_campaigns,
    _tokens,
)
from orchestrate.nl.validator import NormalizedRequest

FOLLOW_UP = "follow_up"
CHANGE_REQUEST = "change_request"
AMBIGUOUS = "ambiguous"

_FOLLOW_SIGNALS = re.compile(
    r"\b("
    r"why|explain|how much|how did|how does|remaining|unallocated|unused|"
    r"evidence|show me the evidence|supporting records|"
    r"which constraint|what happened|what did you recommend|"
    r"what was your recommendation|what have you recommended|"
    r"what would need to change|what would have to change|"
    r"that allocation|the previous|"
    r"what changed|changed|original|proposed|both versions|perform better|"
    r"will it work|rewrite|tell me more|last|previous recommendation|"
    r"that recommendation|previous plan|just suggested|that again|"
    r"same creative|does it work|current\b[^.]{0,30}\b(?:recommendation|plan|result)"
    r")\b",
    re.I,
)
_CHANGE_SIGNALS = re.compile(
    r"\b(instead|switch to|change the|set the|new budget|increase|decrease|"
    r"reallocate|move the|what if|what about|update the|start over|new plan|"
    r"different (campaign|case|brand)|increas\w*|decreas\w*|rais\w*|lower\w*|"
    r"reduc\w*|boost\w*)\b",
    re.I,
)
_SAME_CAMPAIGN = re.compile(
    r"\b(same campaign|same client|same brand|keep the campaign|"
    r"still the same campaign)\b",
    re.I,
)
_MARKET_TERM = (
    r"\b(?:market|location|region)\b"
    r"(?!\s+(?:the|it|them|this|that|your|our|their)\b)"
    r"(?!\s+(?:share|positioning|segment|place)\b)"
    r"(?!\s+(?:tbd|unknown|unclear|pending|to be determined)\b)"
)
_SAME_MARKET = re.compile(
    r"\bsame\s+" + _MARKET_TERM + r"|"
    r"\b(?:keep|retain|preserve|use|stick to|stay in)\s+(?:the\s+)?"
    r"(?:same|existing|current)\b[^.]{0,60}?" + _MARKET_TERM + r"|"
    r"\b(?:same|existing|current)\b[^.]{0,30}?" + _MARKET_TERM,
    re.I,
)
_CONTINUATION = re.compile(
    r"\b(what about|how about|try|consider|can we target|could we target|"
    r"target|rather than|instead)\b",
    re.I,
)
_CASE_OR_CAMPAIGN = re.compile(r"\b(campaign_\d+|case_\d+)\b", re.I)
_NEW_ADVERTISER = re.compile(
    r"different (?:advertiser|campaign|client|brand|company)|"
    r"another (?:advertiser|campaign|client|brand)|"
    r"new advertiser|switch advertiser|"
    r"don't assume .{0,60}requirements",
    re.I,
)

_NEW_CAMPAIGN = re.compile(
    r"\b(?:"
    r"(?:(?:completely|entirely)\s+new|brand[- ]new|new)"
    r"(?:\s+[\w'-]+){0,5}\s+campaign|"
    r"not\s+an\s+existing(?:\s+[\w'-]+){0,5}\s+campaign|"
    r"launch\s+(?:a|an)\s+(?:(?:completely|entirely)\s+)?new"
    r"(?:\s+[\w'-]+){0,5}\s+campaign|"
    r"new\s+campaign\s+from\s+scratch"
    r")\b",
    re.I,
)


def new_campaign_requested(message: str) -> bool:
    """Whether the user explicitly wants a campaign created from scratch."""
    return bool(_NEW_CAMPAIGN.search(message))


_CONSTRAINT_CHANGE = re.compile(
    r"\b(?:change|set|update)\b[^.]{0,60}\b(?:limit|guardrail|requirement|cap)\b|"
    r"\bre-?evaluate\b",
    re.I,
)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_PENDING_QUESTION = re.compile(
    r"remind me what you (?:were|are) asking|what (?:information|else) do you need|"
    r"why are you asking|what was the pending|what do you need to know|"
    r"what were you asking",
    re.I,
)


def new_advertiser_requested(message: str) -> bool:
    """Whether the text explicitly moves to a different advertiser/campaign."""
    return bool(_NEW_ADVERTISER.search(message))


def names_other_campaign(message: str, state, store) -> bool:
    """Whether the text names a campaign other than the active one."""
    if state is None or state.discovery.campaign_id is None:
        return False
    named = {match.campaign_id for match in _match_campaigns(message, store)}
    return bool(named - {state.discovery.campaign_id})


def is_constraint_change(message: str) -> bool:
    """Whether the text asks to change a limit of the current recommendation."""
    return bool(_CONSTRAINT_CHANGE.search(message))


def requested_guardrail_limit(message: str):
    """The percentage that follows an explicit 'change ... to N%' clause.

    A later sentence such as "do not retain the previous 12% limit" is not
    picked up because only the first 'to N%' after a change verb is used.
    """
    match = re.search(
        r"\b(?:change|set|update|use)\b[^.]{0,80}?\bto\s+(\d+(?:\.\d+)?)\s*%",
        message,
        re.I,
    )
    if match:
        return Decimal(match.group(1))
    match = re.search(
        r"\b(limit|guardrail|requirement)\b[^.]{0,30}?(\d+(?:\.\d+)?)\s*%",
        message,
        re.I,
    )
    return Decimal(match.group(2)) if match else None


@dataclass(frozen=True, slots=True)
class ConversationState:
    """Everything one successful turn leaves for the next turn."""

    source: str
    discovery: DiscoveryResult
    normalized: NormalizedRequest
    bundle: CaseBundle
    metrics: CaseMetrics
    plan: AllocationPlan
    row: FinalRow
    facts: dict
    last_user_message: str
    historical_budget_usd: Decimal | None = None
    references: object | None = None
    creative_snapshot: object | None = None
    previous_creative: object | None = None
    pending_clarification: str | None = None
    pending_request_text: str | None = None


def same_campaign_requested(message: str) -> bool:
    """Whether the user explicitly asks to keep the same campaign."""
    return bool(_SAME_CAMPAIGN.search(message))


_DIFFERENT_MARKET = re.compile(
    r"\b(?:different|another|new|switch|change|not|drop|discard|ignore)\b"
    r"[^.]{0,20}\b(?:market|location|region)\b",
    re.I,
)


def same_market_requested(message: str) -> bool:
    """Whether the user explicitly asks to retain the previous market.

    A sentence that asks for a *different* market never counts, even when it
    also contains "same campaign".
    """
    if _DIFFERENT_MARKET.search(message):
        return False
    return bool(_SAME_MARKET.search(message))


def market_continuation_requested(
    message: str,
    state: ConversationState | None,
    *,
    store=None,
) -> bool:
    """Whether the message asks to move the existing campaign to a market.

    Only the campaign identity may be reused. The caller must still resolve
    markets, budget and guardrails from the new text.
    """
    if state is None or not _CONTINUATION.search(message):
        return False
    if new_advertiser_requested(message):
        return False
    if store is None:
        return True
    if not _mentioned_markets(message, store):
        return False
    named = {match.campaign_id for match in _match_campaigns(message, store)}
    if named and state.discovery.campaign_id not in named:
        # An explicit different brand/campaign wins; the old state is dead.
        return False
    return True


def reset_state() -> None:
    """The only reset value: no context survives a failed or finished turn."""
    return None


def _mentioned_markets(message: str, store) -> set[str]:
    """Known dataset market names mentioned in the message.

    Exact phrase matches win over token-subset matches, mirroring discovery,
    so "New York City" does not also count as "New York".
    """
    tokens = _tokens(message)
    names = {
        name
        for scope in store.scopes.all()
        for name in (scope.region, scope.country)
        if name
    }
    exact = {
        name
        for name in names
        if _location_match(name, tokens, message) == "exact"
    }
    if exact:
        return exact
    return {
        name
        for name in names
        if _location_match(name, tokens, message) == "subset"
    }


def classify_message(
    message: str,
    state: ConversationState | None,
    *,
    store=None,
) -> str:
    """Classify one message conservatively.

    ``store`` is optional; when given, brand names are matched with the same
    catalog discovery uses, so naming a different campaign is a change request.
    """
    if state is None:
        return CHANGE_REQUEST

    if state.pending_clarification and _PENDING_QUESTION.search(message):
        return FOLLOW_UP

    if new_advertiser_requested(message):
        return CHANGE_REQUEST

    if store is not None:
        named = {match.campaign_id for match in _match_campaigns(message, store)}
        if named and state.discovery.campaign_id not in named:
            return CHANGE_REQUEST

    explicit = {item.lower() for item in _CASE_OR_CAMPAIGN.findall(message)}
    if explicit:
        known = {
            value.lower()
            for value in (state.discovery.campaign_id, state.discovery.case_id)
            if value
        }
        if explicit - known:
            return CHANGE_REQUEST

    if store is not None:
        mentioned = _mentioned_markets(message, store)
        stored = set(state.discovery.locations)
        if mentioned and not (mentioned & stored):
            # A new market is a new request, never a follow-up, even if the
            # message is phrased as a question.
            return CHANGE_REQUEST

    follow = bool(_FOLLOW_SIGNALS.search(message))
    change = bool(_CHANGE_SIGNALS.search(message)) or same_campaign_requested(
        message
    )
    if follow and change:
        return AMBIGUOUS
    if follow:
        return FOLLOW_UP
    if change:
        return CHANGE_REQUEST
    return AMBIGUOUS
