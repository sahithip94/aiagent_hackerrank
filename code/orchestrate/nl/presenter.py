
"""Conversational presentation for the experimental marketing agent.

Turns the stored conversation state and fact sheet into short, natural
replies: the answer to the user's question first, then only the context that
matters. Nothing is recomputed and no value is invented; every sentence comes
from a validated fact.

No stage runs here and nothing is mutated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from orchestrate.nl.references import ReferenceIndex

_EMPTY_INDEX = ReferenceIndex(
    ads={}, scopes={}, deliveries={}, cases={}, campaigns={}
)

BUDGET_EXPLICIT = "explicit"
BUDGET_INHERITED = "inherited"
BUDGET_SYSTEM = "system"

_MONEY_IN_TEXT = re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)")
_AMOUNT_WORDS = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:dollars|usd)", re.I)

_BUDGET_WORDS = (
    "budget",
    "remaining",
    "unused",
    "unallocated",
    "left",
    "spent",
    "spend",
    "cap",
    "why",
)
_CREATIVE_WORDS = ("creative", "copy", "opening", "sentence", "still", "video")
_EVIDENCE_WORDS = (
    "evidence",
    "records",
    "show me",
    "source",
    "cite",
    "details",
    "metric",
)
_PENDING_QUESTION = re.compile(
    r"remind me what you (?:were|are) asking|what (?:information|else) do you need|"
    r"why are you asking|what was the pending|what do you need to know|"
    r"what were you asking",
    re.I,
)


def humanize_metric(name: str) -> str:
    """``kit_eligibility_rejection_rate`` -> ``kit eligibility rejection rate``."""
    return " ".join(part for part in (name or "").split("_") if part)


def _num(value) -> str:
    if value is None:
        return "n/a"
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    if number == number.to_integral_value():
        return str(int(number))
    return format(number.quantize(Decimal("0.01")), "f")


def _money(value) -> str:
    if value is None or value == "":
        return "n/a"
    text = str(value)
    return text if text.startswith("$") else f"${text}"


def _allocated(facts) -> Decimal:
    return sum(
        (Decimal(item["amount_usd"]) for item in facts["allocations"]),
        Decimal("0"),
    )


def _market_caps(facts):
    return [
        market for market in facts["markets"] if market["scope_cap_usd"] is not None
    ]


def _has_inherited_budget(facts) -> bool:
    provenance = facts.get("budget_provenance") or {}
    return provenance.get("state") == BUDGET_INHERITED


def _is_limit_change(facts) -> bool:
    return facts.get("prior_limit_pct") is not None


def _historical_budget_notice(facts) -> str:
    provenance = facts.get("budget_provenance") or {}
    historical = provenance.get("historical_usd")

    if historical is None:
        historical = provenance.get("applied_usd")

    parts = [
        f"The historical case's {_money(historical)} budget is reference data "
        "only, not an approved planning budget."
    ]

    for item in facts["metrics"]:
        details = []

        if (
            item["primary_status"] == "confirmed"
            and item["primary_value_usd"] is not None
        ):
            details.append(
                f"{humanize_metric(item['primary_metric'])} was "
                f"{_money(item['primary_value_usd'])}"
            )

        if item["guardrail_value_pct"] is not None:
            status = (
                "passed"
                if item["guardrail_passes"] is True
                else "failed"
                if item["guardrail_passes"] is False
                else "not confirmed"
            )
            details.append(
                f"{humanize_metric(item['guardrail_metric'])} was "
                f"{item['guardrail_value_pct']}% ({status}; "
                f"{item['guardrail_limit_pct']}% limit)"
            )

        if details:
            parts.append(
                f"Historical performance for {item['ad_id']}: "
                + "; ".join(details)
                + "."
            )

    parts.append(
        "What budget would you like me to use for the planning recommendation?"
    )
    return " ".join(parts)


def _no_approved_budget_answer() -> str:
    """Answer recommendation questions without implying an allocation exists."""
    return (
        "I haven't made a spending recommendation yet because "
        "you haven't provided an approved budget. Historical "
        "performance figures are reference data only. "
        "What budget would you like me to use?"
    )


def _why_primary(item, objective: str) -> str:
    if item["primary_value_usd"] is None:
        return ""
    if objective == "net_value":
        return f"the highest net value at {_money(item['primary_value_usd'])}"
    if objective == "max_confirmed_outcomes":
        return f"the most confirmed outcomes ({item['primary_value_usd']})"
    return (
        "the strongest confirmed cost per outcome at "
        f"{_money(item['primary_value_usd'])}"
    )


@dataclass(frozen=True, slots=True)
class BudgetProvenance:
    """Where the applied budget came from: the user, the case, or the model."""

    state: str
    applied_usd: Decimal
    stated_usd: Decimal | None
    historical_usd: Decimal


def stated_amounts(message: str) -> tuple[Decimal, ...]:
    """Dollar amounts written in the user's own message, in order."""
    found = [
        Decimal(match.replace(",", ""))
        for match in _MONEY_IN_TEXT.findall(message or "")
    ]
    found += [
        Decimal(match.replace(",", ""))
        for match in _AMOUNT_WORDS.findall(message or "")
    ]
    return tuple(dict.fromkeys(found))


def budget_provenance(
    historical_usd: Decimal | None,
    interpretation_usd: Decimal | None,
    user_text: str,
) -> BudgetProvenance:
    """Classify the applied budget without trusting the interpretation alone.

    * explicit - the applied amount is one the user actually wrote;
    * inherited - no user amount applies and the historical case's budget is used;
    * system - the interpretation supplied an amount the user never wrote and
      that differs from the historical case.
    """
    historical = historical_usd if historical_usd is not None else Decimal("0")
    applied = interpretation_usd if interpretation_usd is not None else historical
    stated = stated_amounts(user_text)

    if applied in stated:
        return BudgetProvenance(BUDGET_EXPLICIT, applied, applied, historical)

    if applied == historical:
        return BudgetProvenance(BUDGET_INHERITED, applied, None, historical)

    return BudgetProvenance(BUDGET_SYSTEM, applied, None, historical)


def describe_context(state) -> str:
    """Say what the user asked for versus what the historical case supplied."""
    normalized = state.normalized
    historical = state.discovery.inherited_guardrail
    parts: list[str] = []

    provenance = budget_provenance(
        getattr(state, "historical_budget_usd", None),
        normalized.budget_usd,
        state.last_user_message,
    )

    if provenance.state == BUDGET_EXPLICIT:
        parts.append(
            f"You asked for a {_money(_num(provenance.applied_usd))} budget."
        )
        if provenance.historical_usd != provenance.applied_usd:
            parts.append(
                "The historical case used "
                f"{_money(_num(provenance.historical_usd))}."
            )

    elif provenance.state == BUDGET_INHERITED:
        parts.append(
            f"The historical case's {_money(_num(provenance.applied_usd))} "
            "budget is reference data only, not an approved planning budget."
        )

    else:
        parts.append(
            f"I used a {_money(_num(provenance.applied_usd))} budget supplied "
            "by the interpretation; it was not in your message and differs "
            f"from the historical {_money(_num(provenance.historical_usd))} "
            "budget."
        )

    if normalized.secondary_constraint is not None:
        metric, _, limit = normalized.secondary_constraint

        if historical is not None and (
            limit != Decimal(historical[2]) or metric != historical[0]
        ):
            parts.append(
                f"You asked for a {_num(limit)}% {humanize_metric(metric)} limit; "
                f"the historical case used {historical[2]}%."
            )
        else:
            parts.append(
                f"The {_num(limit)}% {humanize_metric(metric)} limit matches "
                "the historical case."
            )

    elif historical is not None:
        parts.append(
            f"I kept the {historical[2]}% {humanize_metric(historical[0])} limit "
            "from the most recent compatible historical case."
        )

    return " ".join(parts)


def _sanitize(text: str, references: ReferenceIndex | None) -> str:
    """Final guarantee: no internal identifier reaches the user."""
    return (references or _EMPTY_INDEX).sanitize(text)


def _wants_comparison(question: str) -> bool:
    return bool(
        re.search(
            r"\b(compare|comparison|original|side[- ]by[- ]side|diff|versus|vs|both)\b",
            question or "",
            re.I,
        )
    )


def _semantic_change(original: str, proposed: str) -> str:
    """One or two sentences about the meaningful change, never a word diff.

    The explanation is derived from the actual text transformation, so it
    never invents a reason or a performance claim.
    """
    parts: list[str] = []
    need = re.match(r"Need\s+(.+?)\s+for\s+(.+?)\?", proposed, re.I)
    owner = re.match(r"Own\s+(.+?)\s+and\s+need\s+(.+?)\?", original, re.I)

    if need and owner:
        parts.append(
            "The revised version speaks directly to someone who needs "
            f"{need.group(1)}, instead of asking them to own "
            f"{owner.group(1)} first."
        )

    if ", then " in proposed and " and " in original:
        parts.append("It also makes the next steps flow more naturally.")

    if not parts:
        if len(proposed) < len(original):
            parts.append(
                "The revised version keeps the same claims in fewer words."
            )
        else:
            parts.append(
                "The revised version keeps the same claims with clearer "
                "wording."
            )

    return " ".join(parts[:2])


def present_turn(state, question: str) -> str:
    """A natural opening answer for a freshly built decision."""
    return _sanitize(
        _present_turn_raw(state, question),
        getattr(state, "references", None),
    )


def _present_turn_raw(state, question: str) -> str:
    facts = state.facts
    objective = facts["case"]["objective"]
    paragraphs: list[str] = []

    allocations = facts["allocations"]

    if _has_inherited_budget(facts):
        # Historical budget is evidence, not spending authorization.
        paragraphs.append(_historical_budget_notice(facts))

        failed = [
            item
            for item in facts["metrics"]
            if item["guardrail_passes"] is False
            and item["guardrail_value_pct"] is not None
        ]

        pending = [
            item
            for item in facts["metrics"]
            if item["guardrail_status"] == "pending"
        ]

        if failed:
            first = failed[0]
            text = (
                f"{first['ad_id']} in {first['market']} has a "
                f"{humanize_metric(first['guardrail_metric'])} of "
                f"{first['guardrail_value_pct']}%, above the "
                f"{first['guardrail_limit_pct']}% limit, so it no longer qualifies."
            )

            if _is_limit_change(facts):
                text += " That leaves $0 allocated under the current guardrail."

                prior = facts.get("prior_limit_pct")
                if prior is not None:
                    text += f" The earlier decision at {prior}% is unchanged."

            paragraphs.append(text)

        elif pending:
            paragraphs.append(
                "The remaining results are still pending, so the guardrail "
                "is not established."
            )

        elif allocations and _is_limit_change(facts):
            first = allocations[0]
            paragraphs.append(
                f"{first['ad_id']} in {first['market']} passes the updated "
                "guardrail. I still need an approved budget before giving "
                "a dollar allocation."
            )

    else:
        # Normal recommendation when the budget is approved.
        if allocations:
            first = allocations[0]
            text = (
                f"I'd put {_money(first['amount_usd'])} into {first['ad_id']} "
                f"for {first['market']}."
            )

            why = _why_primary(first, objective)

            if why:
                text += f" It has {why}"

                if (
                    first["guardrail_passes"] is True
                    and first["guardrail_value_pct"]
                ):
                    text += (
                        f", and its {humanize_metric(first['guardrail_metric'])} is "
                        f"{first['guardrail_value_pct']}%, within the "
                        f"{first['guardrail_limit_pct']}% limit."
                    )
                elif first["guardrail_status"] != "confirmed":
                    text += (
                        f"; its {humanize_metric(first['guardrail_metric'])} is "
                        f"still {first['guardrail_status']}."
                    )
                else:
                    text += "."

            if len(allocations) > 1:
                others = "; ".join(
                    f"{item['ad_id']} in {item['market']} "
                    f"({_money(item['amount_usd'])})"
                    for item in allocations[1:]
                )
                text += f" I'd also fund {others}."

            paragraphs.append(text)

        else:
            failed = [
                item
                for item in facts["metrics"]
                if item["guardrail_passes"] is False
                and item["guardrail_value_pct"] is not None
            ]

            pending = [
                item
                for item in facts["metrics"]
                if item["guardrail_status"] == "pending"
            ]

            if failed:
                first = failed[0]
                text = (
                    f"I wouldn't commit money today: {first['ad_id']} in "
                    f"{first['market']} has a "
                    f"{humanize_metric(first['guardrail_metric'])} of "
                    f"{first['guardrail_value_pct']}%, above the "
                    f"{first['guardrail_limit_pct']}% limit, so it no longer "
                    "qualifies."
                )

                text += (
                    " That leaves $0 allocated from the "
                    f"{_money(facts['case']['budget_usd'])} budget."
                )

                if len(failed) > 1:
                    text += (
                        f" {len(failed) - 1} other placement(s) also miss it."
                    )

            elif pending:
                text = (
                    "I wouldn't commit money today: the remaining results are "
                    "still pending, so the guardrail is not established."
                )

            else:
                text = (
                    "I wouldn't commit money today: nothing clears both the "
                    "performance guardrail and the available spending caps."
                )

            prior = facts.get("prior_limit_pct")

            if (
                prior is not None
                and prior != facts["case"]["guardrail"]["limit_pct"]
            ):
                text += f" The earlier decision at {prior}% is unchanged."

            paragraphs.append(text)

        # Unallocated budget is discussed only when the budget is approved.
        unallocated = facts["unallocated_budget_usd"]

        if unallocated != "0":
            caps = _market_caps(facts)
            cap_blocked = any(
                item["skip_category"] == "placement_cap"
                for item in facts["alternatives"]
            )

            if unallocated == facts["case"]["budget_usd"]:
                opening = (
                    "None of the "
                    f"{_money(facts['case']['budget_usd'])} budget can be committed"
                )
            else:
                opening = (
                    f"{_money(unallocated)} of your "
                    f"{_money(facts['case']['budget_usd'])} stays unallocated"
                )

            if caps and cap_blocked:
                text = (
                    f"{opening}: {caps[0]['market']}'s placement is capped at "
                    f"{_money(caps[0]['scope_cap_usd'])} and that cap is already "
                    "fully used. A larger budget alone would not help unless that "
                    "capacity changes."
                )
            elif cap_blocked:
                text = (
                    f"{opening}: the remaining placements have no spending capacity."
                )
            else:
                text = (
                    f"{opening}: no remaining placement has both a passing "
                    "guardrail and spending room."
                )

            paragraphs.append(text)

        else:
            paragraphs.append("The full budget is committed.")

    # Creative recommendations are independent of budget authorization.
    if facts["creative"]:
        item = facts["creative"][0]
        proposed = item["proposed_change"] or ""

        if _wants_comparison(question):
            text = (
                f"Original: “{item['reference'] or ''}”.\n\n"
                f"Proposed: “{proposed}”."
            )
            text += " " + _semantic_change(
                item["reference"] or "",
                proposed,
            )
        else:
            text = f"Suggested ad copy\n\n“{proposed}”"

            if item["reason"]:
                text += f"\n\n{item['reason']}"

            text += "\n\nPerformance has not yet been verified."

        paragraphs.append(text)

    return "\n\n".join(
        paragraph for paragraph in paragraphs if paragraph
    )


def _placement_answer(facts) -> str:
    """Why the funded placement was selected, from the fact sheet only."""
    allocations = facts["allocations"]

    if not allocations:
        return (
            "Nothing cleared both the guardrail and the spending caps, so "
            "there is no placement to justify today."
        )

    first = allocations[0]
    text = (
        f"I chose {first['ad_id']} in {first['market']} because it had "
        f"{_why_primary(first, facts['case']['objective'])}"
    )

    if first["guardrail_passes"] is True and first["guardrail_value_pct"]:
        text += (
            f" while its {humanize_metric(first['guardrail_metric'])} passed at "
            f"{first['guardrail_value_pct']}% against the "
            f"{first['guardrail_limit_pct']}% limit"
        )

    text += "."

    if first["binding_constraint"]:
        text += (
            f" The {first['binding_constraint'].replace('_', ' ')} was the "
            "binding limit."
        )

    analysed = [
        entry for entry in facts["comparisons"] if entry["status"] == "analyzed"
    ]

    if analysed and analysed[0]["finding"]:
        text += f" The completed comparison found: {analysed[0]['finding']}"

    return text


def _budget_answer(facts) -> str:
    provenance = facts.get("budget_provenance")
    lead = ""

    if provenance:
        applied = provenance.get("applied_usd")

        if provenance.get("state") == BUDGET_EXPLICIT:
            lead = f"You asked for the ${applied} budget. "
        elif provenance.get("state") == BUDGET_INHERITED:
            lead = (
                f"The historical case's ${applied} budget is reference data "
                "only, not an approved planning budget. "
            )
        else:
            lead = (
                f"The ${applied} budget came from the interpretation, "
                "not your message. "
            )

    if _has_inherited_budget(facts):
        return lead + (
            "I need you to provide or explicitly approve a budget before "
            "I can give a dollar allocation."
        )

    unallocated = facts["unallocated_budget_usd"]
    alternatives = facts["alternatives"]
    caps = _market_caps(facts)

    cap_alternatives = [
        item for item in alternatives if item["skip_category"] == "placement_cap"
    ]

    if unallocated == "0":
        return lead + "The full requested budget is committed; nothing is left over."

    if caps or cap_alternatives:
        market = caps[0]["market"] if caps else cap_alternatives[0]["market"]
        cap = caps[0]["scope_cap_usd"] if caps else None

        text = (
            f"{market}'s placement cap was already used"
            + (f" ({_money(cap)} is fully committed)" if cap else "")
            + f", so the remaining {_money(unallocated)} has nowhere safe to go."
        )
    else:
        text = (
            f"The {_money(unallocated)} is unallocated: no remaining placement "
            "has both a passing guardrail and spending room."
        )

    text += (
        " What would need to change is the placement capacity, not the budget "
        "- a larger budget alone would not help."
    )

    if facts["pending"]:
        text += " A pending result could also change this when it settles."

    return lead + text


def _quote(text: str) -> str:
    inner = (text or "").strip()
    ending = "" if inner.endswith((".", "!", "?")) else "."
    return f"“{inner}”{ending}"


def _creative_answer(facts, question: str = "") -> str:
    active = facts["creative"][0] if facts["creative"] else None
    previous = facts.get("previous_creative")
    item = active if active is not None else previous

    if item is None:
        return (
            "There isn't a creative recommendation I can support from this "
            "case's evidence."
        )

    active_market = facts.get("active_market")
    lowered = (question or "").lower()

    if active is not None:
        market = active_market

    elif previous is not None:
        if active_market and active_market.lower() in lowered:
            support = facts.get("brief_support") or {}
            previous_market = previous.get("market") or "the earlier market"
            previous_copy = previous.get("proposed_change") or ""

            if support.get("market_supported") and support.get("creative_supported"):
                opening = (
                    f"The {active_market} brief covers the same product, offer "
                    f"and audience, so this message is grounded in the brief "
                    f"for {active_market}. I have no {active_market} "
                    "performance evidence for it. "
                )
            else:
                missing = []

                if not support.get("market_supported"):
                    missing.append(f"the brief does not mention {active_market}")

                if not support.get("creative_supported"):
                    missing.append(
                        "the message's claims are not covered by the brief"
                    )

                reason = "; ".join(missing) or (
                    "there is no market-specific creative evidence"
                )

                opening = (
                    f"I can't ground a {active_market} creative yet: {reason}. "
                )

            return (
                opening
                + f"Previously generated copy (written for {previous_market}; "
                f"not optimized or tested for {active_market}): "
                + _quote(previous_copy)
            )

        market = previous.get("market")

    else:
        market = None

    prefix = f"For {market}: " if market else ""
    proposed = item["proposed_change"] or ""
    original = item["reference"] or ""

    if re.search(r"what was the original|only the original", lowered):
        return prefix + f"Original: {_quote(original)}"

    if _wants_comparison(question):
        text = (
            prefix + f"Original: {_quote(original)}\n\n"
            f"Proposed: {_quote(proposed)}"
        )
        differences = _semantic_change(original, proposed)
        text += " " + differences
        return text

    if re.search(
        r"what changed|what's changed|which words|why did you change|difference|rewrite",
        lowered,
    ):
        return prefix + _semantic_change(original, proposed)

    if re.search(
        r"perform better|will it work|work better|more effective|worth it|improve|better",
        lowered,
    ):
        text = (
            "We can't know that from the copy alone - it needs an experiment. "
            "The right test is an A/B comparison of the current copy against "
            "this variant with the same audience, placement and spend, judged on "
            "cost per outcome while the campaign's guardrail stays within its "
            "limit."
        )

        proposed_tests = [
            entry for entry in facts["comparisons"] if entry["status"] == "proposed"
        ]

        if proposed_tests and proposed_tests[0]["decision_rule"]:
            rule = proposed_tests[0]["decision_rule"]
            metric = facts["case"]["guardrail"]["metric"]
            text += (
                " Decision rule: "
                f"{rule.replace(metric, humanize_metric(metric))}"
            )

        return text

    text = prefix + f"Suggested ad copy\n\n{_quote(proposed)}"

    if item["reason"]:
        text += f"\n\n{item['reason']}"

    text += "\n\nPerformance has not yet been verified."
    return text


def _last_result_answer(facts) -> str:
    """A concise recap that never presents inherited spend as a recommendation."""
    if _has_inherited_budget(facts):
        return _no_approved_budget_answer()

    allocations = facts["allocations"]

    if allocations:
        funded = ", ".join(
            f"{item['ad_id']} in {item['market']} ({_money(item['amount_usd'])})"
            for item in allocations
        )
        text = f"Last time I recommended funding {funded}."
    else:
        text = "Last time I recommended holding and committing nothing."

    if facts["unallocated_budget_usd"] != "0":
        text += f" {_money(facts['unallocated_budget_usd'])} stayed unallocated."

    if facts["creative"]:
        text += (
            " The creative suggestion was: "
            f"“{facts['creative'][0]['proposed_change']}”."
        )

    return text


def _evidence_answer(facts) -> str:
    details = [item["detail"] for item in facts["evidence"]]

    if not details:
        return "No supporting records were cited for this plan."

    return "Here is the evidence behind the plan:\n" + "\n".join(
        f"- {detail}" for detail in details
    )


def _ad_answer(facts, ad_id: str) -> str:
    if _has_inherited_budget(facts):
        return _historical_budget_notice(facts)

    for item in facts["allocations"]:
        if item["ad_id"] == ad_id:
            text = (
                f"{ad_id} is funded at {_money(item['amount_usd'])} in "
                f"{item['market']}, limited by "
                f"{item['binding_constraint'].replace('_', ' ')}."
            )

            if item["guardrail_value_pct"] is not None:
                text += (
                    f" Its {humanize_metric(item['guardrail_metric'])} is "
                    f"{item['guardrail_value_pct']}% against the "
                    f"{item['guardrail_limit_pct']}% limit."
                )

            return text

    for item in facts["alternatives"]:
        if item["ad_id"] == ad_id:
            text = (
                f"{ad_id} in {item['market']} was not funded: "
                f"{item['skip_phrase']}."
            )

            if item["guardrail_value_pct"] is not None:
                text += (
                    f" Its {humanize_metric(item['guardrail_metric'])} was "
                    f"{item['guardrail_value_pct']}% against the "
                    f"{item['guardrail_limit_pct']}% limit."
                )

            return text

    return f"I don't have a stored record for {ad_id}."


def present_followup(
    facts,
    question: str,
    references: ReferenceIndex | None = None,
) -> str:
    """A short prose answer to a follow-up, or an honest missing-information note."""
    return _sanitize(_present_followup_raw(facts, question), references)


def _present_followup_raw(facts, question: str) -> str:
    text = question.lower()
    pending = facts.get("pending_clarification")

    if pending and _PENDING_QUESTION.search(question or ""):
        answer = f"I was asking: {pending}"

        if facts.get("pending_request_text"):
            answer += f" You said: “{facts['pending_request_text']}”."

        answer += (
            " I don't want to assume the previous advertiser's requirements apply."
        )
        return answer

    creative_cue = re.search(
        r"creative|ad copy|the copy|original|proposed|what changed|"
        r"perform better|will it work|rewrite|versions|version",
        text,
    )

    if (
        (facts["creative"] or facts.get("previous_creative"))
        and creative_cue
        and not any(
            word in text for word in ("budget", "allocat", "unallocated", "cap")
        )
    ):
        return _creative_answer(facts, question)

    # Evidence remains available even when the budget is inherited.
    if any(word in text for word in _EVIDENCE_WORDS):
        return _evidence_answer(facts)

    # Never expose inherited-budget allocations as recommendations.
    if _has_inherited_budget(facts):
        if re.search(
            r"\bwhat did you recommend\b|"
            r"\bwhat was your recommendation\b|"
            r"\bwhat have you recommended\b|"
            r"\bwhat did you suggest\b|"
            r"\bwhat was your suggestion\b",
            text,
        ):
            return _no_approved_budget_answer()

        if re.search(
            r"\blast\b|previous (?:recommendation|plan)|"
            r"that recommendation|what you just suggested|"
            r"explain that again|"
            r"current\b[^.]{0,30}\b(?:recommendation|plan|result)",
            text,
        ):
            return _last_result_answer(facts)

        return _historical_budget_notice(facts)

    if re.search(
        r"\blast\b|previous (?:recommendation|plan)|that recommendation|"
        r"what you just suggested|explain that again|"
        r"current\b[^.]{0,30}\b(?:recommendation|plan|result)",
        text,
    ):
        return _last_result_answer(facts)

    strict_budget = any(
        word in text
        for word in (
            "budget",
            "remaining",
            "unused",
            "unallocated",
            "left",
            "spent",
            "spend",
            "cap",
        )
    )

    placement_cue = re.search(
        r"placement|advert|\bad\b|choose|chose|selected|market|scope", text
    )

    if placement_cue and not strict_budget:
        return _placement_answer(facts)

    intent = "general"

    if any(word in text for word in _EVIDENCE_WORDS):
        intent = "evidence"

    elif any(word in text for word in _CREATIVE_WORDS) and not any(
        word in text for word in ("unused", "unallocated", "remaining", "$")
    ):
        intent = "creative"

    elif strict_budget:
        intent = "budget"

    if intent == "evidence":
        return _evidence_answer(facts)

    if intent == "creative":
        return _creative_answer(facts, question)

    if intent == "budget":
        return _budget_answer(facts)

    known_ads = {
        item["ad_id"]
        for item in (*facts["allocations"], *facts["alternatives"])
    }
    mentioned = [ad for ad in known_ads if ad.lower() in text]

    if mentioned:
        return _ad_answer(facts, mentioned[0])

    return (
        "I don't have enough stored detail to answer that. Ask about the "
        "budget, a placement, an ad or the creative direction - or start a "
        "new request."
    )


def present_summary(facts) -> str:
    """A concise conversational summary used when no state-specific wording is needed."""
    if _has_inherited_budget(facts):
        return _historical_budget_notice(facts)

    allocations = facts["allocations"]
    parts: list[str] = []

    if allocations:
        first = allocations[0]
        parts.append(
            f"I'd fund {first['ad_id']} in {first['market']} with "
            f"{_money(first['amount_usd'])}."
        )
    else:
        parts.append("I wouldn't commit money today.")

    if facts["unallocated_budget_usd"] != "0":
        parts.append(
            f"{_money(facts['unallocated_budget_usd'])} stays unallocated "
            "because the remaining placements have no spending room."
        )
    else:
        parts.append("The full budget is committed.")

    if facts["creative"]:
        item = facts["creative"][0]
        parts.append(
            f"I'd also revise the {item['element']}: {item['proposed_change']}"
        )

    return " ".join(parts)
