"""Offline interpretation used when Gemini is unavailable.

It inherits the selected reference case's success event and guardrail and
applies only what the user's text explicitly supplies: a budget, markets,
an objective hint, and creative/comparison asks. Everything is still validated
by ``validator.py``; if the explicit request conflicts with the case, the
validator rejects it and the conversation asks for clarification instead of
fabricating a plan.
"""

from __future__ import annotations

import re
from decimal import Decimal

from orchestrate.data.store import DatasetStore
from orchestrate.plan.comparisons import asks_for_test
from orchestrate.plan.creative import asks_for_creative

from orchestrate.nl.discovery import DiscoveryResult, _OBJECTIVE_HINTS

OFFLINE_NOTICE = "I'm using the available offline reasoning path right now."

_AMOUNT = re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)")


def _case(store: DatasetStore, case_id: str):
    found = store.requests.find(case_id)
    if found is None and store.sample_requests is not None:
        found = store.sample_requests.find(case_id)
    return found


def offline_interpretation(
    store: DatasetStore, discovery: DiscoveryResult, user_text: str
) -> dict:
    """A schema-shaped interpretation that never invents evidence.

    Raises ``ValueError`` when discovery has no selected case.
    """
    case = _case(store, discovery.case_id) if discovery.case_id else None
    if case is None:
        raise ValueError("the offline path needs a resolved reference case")

    amount = _AMOUNT.search(user_text)
    requested_objective = next(
        (
            objective
            for objective, pattern in _OBJECTIVE_HINTS
            if pattern.search(user_text)
        ),
        None,
    )
    quotes: list[str] = []
    if amount:
        quotes.append(amount.group(0))
    for location in discovery.locations:
        if location in user_text:
            quotes.append(location)

    explicit_limit = re.search(
        r"\b(?:to|at)\s+(\d+(?:\.\d+)?)\s*%", user_text, re.I
    )
    limit = (
        Decimal(explicit_limit.group(1))
        if explicit_limit
        else Decimal(case.secondary_limit_pct)
    )
    limit_value = int(limit) if limit == limit.to_integral_value() else limit

    return {
        "campaign_id": discovery.campaign_id,
        "reference_case_id": discovery.case_id,
        "budget_usd": amount.group(1).replace(",", "") if amount else None,
        "include_locations": list(discovery.locations),
        "exclude_locations": [],
        "objective": requested_objective or case.objective,
        "success_event": case.success_event,
        "secondary_constraint": {
            "metric": case.secondary_metric,
            "operator": case.secondary_operator,
            "limit": limit_value,
        },
        "creative_requested": asks_for_creative(user_text),
        "comparison_requested": asks_for_test(user_text),
        "clarification_required": False,
        "clarification_question": None,
        "assumptions": [
            "The offline path inherited the reference case's success event and guardrail."
        ],
        "source_quotes": quotes,
    }
