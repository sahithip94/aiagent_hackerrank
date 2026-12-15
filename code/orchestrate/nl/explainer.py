"""Evidence-grounded conversational explanations for one adapted case.

The explainer never decides anything. It receives the already-final
``(bundle, metrics, plan, row)`` tuple, builds a compact fact sheet that
contains only this case's records, and either renders a deterministic
explanation or validates a Gemini-written one against that fact sheet.

Fact sheet
----------
A plain JSON-ready dict (Decimals as exact strings) with: case context, funded
allocations and their caps, unallocated budget, every unfunded candidate and
its exact skip reason, per-pair metrics and guardrail results, markets and
scope caps, pending/unavailable evidence, creative recommendations, proposed
or analyzed comparisons, and the cited evidence records.

Structured Gemini response
--------------------------
Every prose field is a *claim*::

    {"text": "...", "fact_keys": ["allocations[0].amount_usd"]}

``fact_keys`` are dotted/indexed paths into the fact sheet. A claim is accepted
only when every key exists, every number and date in its text is present under
those keys, and its wording does not contradict the referenced skip reason.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping

from orchestrate.metrics.models import quantize_2dp

from orchestrate.nl.gemini import GeminiConfigError, TokenUsage, api_key_from_env, model_from_env
from orchestrate.nl.presenter import present_followup, present_summary

# ---------------------------------------------------------------------------
# Skip-reason semantics
# ---------------------------------------------------------------------------

_SKIP_CATEGORIES: dict[str, tuple[str, str]] = {
    "guardrail_failed": ("performance_guardrail", "failed the performance guardrail"),
    "pending_primary": ("pending_evidence", "the primary result is still pending"),
    "pending_guardrail": ("pending_evidence", "the guardrail result is still pending"),
    "unavailable_primary": ("pending_evidence", "there is no usable primary value"),
    "unavailable_guardrail": ("pending_evidence", "there is no usable guardrail value"),
    "guardrail_unresolved": ("pending_evidence", "the guardrail is not established"),
    "zero_ad_cap": ("ad_cap", "the ad-specific cap is zero"),
    "zero_scope_cap": ("placement_cap", "the placement cap is zero"),
    "scope_cap_exhausted": ("placement_cap", "the placement cap was already used"),
    "budget_exhausted": ("budget", "the request budget was already used"),
    "no_cap_available": ("placement_cap", "no spend cap is left"),
    "block_not_selected": ("block_rule", "only one indivisible block can be booked"),
    "block_not_positive": ("block_rule", "the projected net value is not positive"),
    "block_cap_conflict": ("block_rule", "the block cap conflicts with the signed quote"),
    "block_exceeds_scope_cap": ("placement_cap", "the block exceeds the placement cap"),
    "block_exceeds_budget": ("budget", "the block exceeds the request budget"),
    "option_plan_not_selected": ("option_plan", "another option subset was chosen"),
    "option_plan_unparsed": ("option_plan", "the option plan could not be parsed"),
    "option_plan_infeasible": ("option_plan", "no option subset is feasible"),
}

_UNDERPERFORMANCE_WORDS = (
    "underperform",
    "poor performance",
    "failed the metric",
    "failed the guardrail",
    "worse result",
)


def classify_skip(reason: str) -> tuple[str, str]:
    """Return ``(category, human phrase)`` for an exact skip reason."""
    return _SKIP_CATEGORIES.get(reason, ("other", "another allocation constraint"))


# ---------------------------------------------------------------------------
# Fact sheet
# ---------------------------------------------------------------------------


def _text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return str(int(value))
        return format(value.quantize(Decimal("0.01")), "f")
    return str(value)


def _market(bundle, scope_id: str) -> str:
    for scope in bundle.scopes:
        if scope.scope_id == scope_id:
            return scope.region or scope.country
    return "the requested market"


def _pair_summary(pair) -> dict:
    secondary = pair.secondary
    return {
        "ad_id": pair.pair.ad_id,
        "market": pair.pair.scope_id,
        "primary_metric": pair.primary.name,
        "primary_value_usd": _text(pair.primary.value),
        "primary_status": pair.primary.status,
        "guardrail_metric": secondary.name,
        "guardrail_operator": secondary.operator,
        "guardrail_limit_pct": secondary.limit,
        "guardrail_value_pct": (
            _text(quantize_2dp(secondary.raw_value))
            if secondary.raw_value is not None
            else None
        ),
        "guardrail_status": secondary.status,
        "guardrail_passes": secondary.meets_limit,
        "evidence_ids": list(pair.evidence_ids),
    }


def build_fact_sheet(bundle, metrics, plan, row) -> dict:
    """Collect everything the explanation may say about this one case.

    Only records of the adapted bundle are used; no other case is consulted.
    """
    request = bundle.request
    pairs = {pair.pair: pair for pair in metrics.pairs}
    funded = {allocation.pair for allocation in plan.allocations}

    allocations = []
    for allocation in plan.allocations:
        pair = pairs[allocation.pair]
        summary = _pair_summary(pair)
        summary.update(
            {
                "market": _market(bundle, allocation.pair.scope_id),
                "amount_usd": _text(allocation.amount_usd),
                "binding_constraint": allocation.binding,
                "ad_cap_usd": _text(allocation.ad_cap_usd),
                "scope_cap_usd": _text(allocation.scope_cap_usd),
            }
        )
        allocations.append(summary)

    alternatives = []
    for skip in plan.skips:
        pair = pairs.get(skip.pair)
        if pair is None:
            continue
        category, phrase = classify_skip(skip.reason)
        summary = _pair_summary(pair)
        summary.update(
            {
                "market": _market(bundle, skip.pair.scope_id),
                "skip_reason": skip.reason,
                "skip_category": category,
                "skip_phrase": phrase,
                "skip_detail": skip.detail,
            }
        )
        alternatives.append(summary)

    markets = [
        {
            "market": scope.region or scope.country,
            "scope_cap_usd": _text(scope.max_spend_usd),
            "eligible": scope.eligible,
        }
        for scope in bundle.scopes
    ]

    pending = [
        {
            "ad_id": pair.pair.ad_id,
            "market": _market(bundle, pair.pair.scope_id),
            "primary_status": pair.primary.status,
            "guardrail_status": pair.secondary.status,
        }
        for pair in metrics.pairs
        if pair.primary.status == "pending" or pair.secondary.status == "pending"
    ]
    unavailable = [
        {
            "ad_id": pair.pair.ad_id,
            "market": _market(bundle, pair.pair.scope_id),
            "primary_status": pair.primary.status,
            "guardrail_status": pair.secondary.status,
        }
        for pair in metrics.pairs
        if "unavailable" in (pair.primary.status, pair.secondary.status)
    ]

    creative = [
        {
            "ad_id": item.ad_variant_id,
            "element": item.element,
            "proposed_change": item.proposed_change,
            "reference": item.reference,
            "reason": item.reason,
            "source_id": item.source_id,
        }
        for item in row.creative_recommendations
    ]
    comparisons = [
        {
            "status": item.status,
            "comparison_id": item.comparison_id,
            "arms": list(item.arms),
            "varied": list(item.varied),
            "held_fixed": list(item.held_fixed),
            "finding": item.finding,
            "decision_rule": item.decision_rule,
            "estimated_cost_usd": _text(item.estimated_cost_usd),
            "available_for_test_usd": _text(item.available_for_test_usd),
            "fits_budget": item.fits_budget,
        }
        for item in row.comparisons
    ]
    evidence = [
        {"source_id": item.source_id, "detail": item.detail}
        for item in row.evidence_refs
    ]

    return {
        "case": {
            "campaign_id": request.campaign_id,
            "reference_case_id": request.case_id,
            "objective": request.objective,
            "budget_usd": _text(request.budget_usd),
            "reporting_cutoff": request.as_of.isoformat(),
            "decision_deadline": request.decision_deadline.isoformat(),
            "guardrail": {
                "metric": request.secondary_metric,
                "operator": request.secondary_operator,
                "limit_pct": request.secondary_limit_pct,
            },
        },
        "allocations": allocations,
        "unallocated_budget_usd": _text(plan.unallocated_usd),
        "allocation_policy": plan.policy,
        "alternatives": alternatives,
        "markets": markets,
        "metrics": [_pair_summary(pair) for pair in metrics.pairs],
        "pending": pending,
        "unavailable": unavailable,
        "creative": creative,
        "comparisons": comparisons,
        "evidence": evidence,
        "evidence_ids": [item["source_id"] for item in evidence],
        "ad_ids": sorted({pair.pair.ad_id for pair in metrics.pairs}),
        "plan_notes": list(plan.notes),
    }


# ---------------------------------------------------------------------------
# Deterministic explanation
# ---------------------------------------------------------------------------


def _money(value: str | None) -> str:
    return f"${value}" if value is not None else "n/a"


def deterministic_explanation(facts: Mapping) -> str:
    """A concise, fully grounded explanation in about ten short lines."""
    case = facts["case"]
    allocations = facts["allocations"]
    alternatives = facts["alternatives"]
    unallocated = facts["unallocated_budget_usd"]
    lines: list[str] = []

    if allocations:
        funded = ", ".join(
            f"{item['ad_id']} in {item['market']} ({_money(item['amount_usd'])})"
            for item in allocations
        )
        lines.append(f"Recommendation: Fund {funded}.")
        first = allocations[0]
        guardrail = (
            f"its {first['guardrail_metric']} passes at "
            f"{first['guardrail_value_pct']}% against the "
            f"{first['guardrail_limit_pct']}% limit"
            if first["guardrail_passes"] is True
            else f"its {first['guardrail_metric']} is "
            f"{first['guardrail_status']}"
        )
        lines.append(
            f"Why selected: {first['ad_id']} has the best "
            f"{first['primary_metric'].replace('_', ' ')} "
            f"({_money(first['primary_value_usd'])}) and {guardrail}."
        )
    else:
        lines.append("Recommendation: Hold; fund nothing today.")

    if alternatives:
        categories = Counter(item["skip_category"] for item in alternatives)
        examples = {}
        for item in alternatives:
            examples.setdefault(item["skip_category"], item)
        pieces = []
        for category, count in categories.most_common():
            example = examples[category]
            phrase = example["skip_phrase"]
            pieces.append(f"{count} x {phrase} (e.g. {example['ad_id']} in {example['market']})")
        lines.append("Alternatives: " + "; ".join(pieces) + ".")
    else:
        lines.append("Alternatives: none were left out.")

    if unallocated == "0":
        lines.append(f"Budget: {_money(case['budget_usd'])} fully allocated.")
    else:
        blockers = Counter(item["skip_category"] for item in alternatives)
        reason = (
            "the funded market's cap is reached"
            if blockers.get("placement_cap")
            else "no remaining pair has a passing guardrail and spend room"
        )
        lines.append(
            f"Budget: {_money(case['budget_usd'])} request; "
            f"{_money(unallocated)} unallocated because {reason}."
        )

    if facts["creative"]:
        item = facts["creative"][0]
        lines.append(f"Creative idea: {item['element']}")
        lines.append(f"Change: {item['proposed_change']}")
        extra = ""
        if item["reference"]:
            ending = "" if item["reference"].endswith((".", "!", "?")) else "."
            extra = f" Reference: {item['reference']}{ending}"
        lines.append(
            f"Why this creative: {item['reason'] or 'grounded in the case records.'}{extra}"
        )
    else:
        lines.append("Creative idea: none is justified by the available evidence.")

    proposed = [item for item in facts["comparisons"] if item["status"] == "proposed"]
    if proposed:
        lines.append(f"Suggested test: {proposed[0]['decision_rule']}")
    else:
        lines.append("Suggested test: none proposed.")

    limitations = [f"evidence cutoff {case['reporting_cutoff']}"]
    if facts["pending"]:
        limitations.append(f"{len(facts['pending'])} pending result(s)")
    if facts["unavailable"]:
        limitations.append(f"{len(facts['unavailable'])} unavailable value(s)")
    limitations.append("guardrail inherited from the selected historical case")
    lines.append("Limitations: " + "; ".join(limitations) + ".")

    if unallocated != "0" and any(
        item["skip_category"] == "placement_cap" for item in alternatives
    ):
        lines.append("Next action: Reopen or reallocate the market cap to use the rest.")
    elif facts["pending"]:
        lines.append("Next action: Revisit when the pending result settles.")
    elif not allocations:
        lines.append("Next action: Hold until a pair clears the guardrail and caps.")
    else:
        lines.append("Next action: Proceed with the funded plan.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Follow-up questions about a stored decision
# ---------------------------------------------------------------------------


def answer_followup(
    facts: Mapping, question: str, references=None
) -> str:
    """Answer a question about the stored decision, conversationally.

    Delegates to the presentation layer. No stage runs and no value is
    invented; when the facts cannot answer, the presentation layer says what
    is missing.
    """
    return present_followup(facts, question, references)


# ---------------------------------------------------------------------------
# Gemini explanation
# ---------------------------------------------------------------------------

_SECTIONS = (
    "recommendation",
    "selected_reasons",
    "alternatives",
    "budget",
    "creative",
    "limitations",
    "next_action",
)


def explanation_schema(fact_keys) -> dict:
    """The Gemini response schema, constrained to this request's fact keys.

    ``fact_keys.items.enum`` lists exactly the paths that exist in the fact
    sheet, so the model cannot invent a key.
    """
    keys = sorted(set(fact_keys))
    claim = {
        "type": "object",
        "additionalProperties": False,
        "required": ["text", "fact_keys"],
        "properties": {
            "text": {"type": "string"},
            "fact_keys": {
                "type": "array",
                "items": {"type": "string", "enum": keys},
                "minItems": 1,
            },
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(_SECTIONS),
        "properties": {
            "recommendation": claim,
            "selected_reasons": {"type": "array", "items": claim},
            "alternatives": {"type": "array", "items": claim},
            "budget": claim,
            "creative": claim,
            "limitations": claim,
            "next_action": claim,
        },
    }

# The explanation is user-facing: only ad variant labels may appear, never
# case, scope, delivery, report, segment or comparison IDs.
_INTERNAL_ID = re.compile(
    r"\b(?:case|scope|delivery|outcome-report|secondary-report|video-segment|ad-limit|ab-test)_\d+\b",
    re.I,
)
_AD_ID = re.compile(r"\bad_\d+\b")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_MONEY = re.compile(r"\$\s*(\d+(?:\.\d+)?)")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_CAUSAL = re.compile(r"\bbecause\b|\bdue to\b", re.I)


def _fact_index(value, prefix: str = "") -> dict[str, object]:
    index: dict[str, object] = {}
    if prefix:
        index[prefix] = value
    if isinstance(value, Mapping):
        for key, item in value.items():
            index.update(_fact_index(item, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(value, list):
        for position, item in enumerate(value):
            index.update(_fact_index(item, f"{prefix}[{position}]"))
    return index


def _leaves(value):
    if isinstance(value, Mapping):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _numbers(value) -> set[str]:
    found: set[str] = set()
    for leaf in _leaves(value):
        if leaf is None:
            continue
        found |= set(_NUMBER.findall(str(leaf)))
    return found


def _dates(value) -> set[str]:
    found: set[str] = set()
    for leaf in _leaves(value):
        if leaf is not None:
            found |= set(_DATE.findall(str(leaf)))
    return found


def _claim_texts(response: Mapping):
    for section in _SECTIONS:
        value = response.get(section)
        if isinstance(value, Mapping):
            yield section, value
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, Mapping):
                    yield section, item


def validate_explanation(response, facts: Mapping) -> tuple[str, ...]:
    """Return every grounding problem; empty means the explanation is usable."""
    problems: list[str] = []
    if not isinstance(response, Mapping):
        return ("the explanation is not a JSON object",)

    index = _fact_index(facts)
    global_numbers = _numbers(facts)
    global_dates = _dates(facts)

    for section in _SECTIONS:
        if section not in response:
            problems.append(f"missing section {section!r}")
            continue
        if (
            section == "alternatives"
            and not facts.get("alternatives")
            and response.get(section) == []
        ):
            continue
        value = response[section]
        items = value if isinstance(value, list) else [value]
        if not items:
            problems.append(f"section {section!r} is empty")
        for item in items:
            if not isinstance(item, Mapping):
                problems.append(f"{section}: claim is not an object")
                continue
            text = item.get("text")
            keys = item.get("fact_keys")
            if not isinstance(text, str) or not text.strip():
                problems.append(f"{section}: claim text is empty")
                continue
            if not isinstance(keys, list) or not keys or not all(
                isinstance(key, str) for key in keys
            ):
                problems.append(f"{section}: claim needs a non-empty fact_keys list")
                continue
            unknown = [key for key in keys if key not in index]
            if unknown:
                problems.append(f"{section}: unknown fact keys {unknown}")
                continue

            if _INTERNAL_ID.search(text):
                problems.append(f"{section}: internal identifier in user-facing text")
            for ad_id in _AD_ID.findall(text):
                if ad_id not in facts["ad_ids"]:
                    problems.append(f"{section}: unknown ad {ad_id}")
            for token_date in _DATE.findall(text):
                if token_date not in global_dates:
                    problems.append(f"{section}: unknown date {token_date}")
            for number in _MONEY.findall(text):
                if number not in global_numbers:
                    problems.append(f"{section}: unknown money value {number}")
            for number in _PERCENT.findall(text):
                if number not in global_numbers:
                    problems.append(f"{section}: unknown percentage {number}")

            referenced = {key: index[key] for key in keys}
            allowed = _numbers(referenced)
            stripped = _DATE.sub(" ", text)
            stripped = _AD_ID.sub(" ", stripped)
            for number in _NUMBER.findall(stripped):
                if number not in allowed:
                    problems.append(
                        f"{section}: number {number} is not in the facts "
                        f"referenced by {keys}"
                    )

            for key in keys:
                if key.endswith(".skip_reason"):
                    reason = str(index[key])
                    category, _ = classify_skip(reason)
                    if category != "performance_guardrail" and any(
                        word in text.lower() for word in _UNDERPERFORMANCE_WORDS
                    ):
                        problems.append(
                            f"{section}: describes {reason!r} as underperformance"
                        )
            if _CAUSAL.search(text):
                allowed_ads = set(_AD_ID.findall(json.dumps(referenced, default=str)))
                if set(_AD_ID.findall(text)) - allowed_ads:
                    problems.append(
                        f"{section}: causal claim mentions an ad outside its facts"
                    )
    return tuple(dict.fromkeys(problems))


def _render_explanation(response: Mapping) -> str:
    """Join validated claims into short conversational paragraphs."""
    opening = [response["recommendation"]["text"]]
    opening.extend(claim["text"] for claim in response["selected_reasons"])
    middle = [claim["text"] for claim in response["alternatives"]]
    middle.append(response["budget"]["text"])
    closing = [
        response["creative"]["text"],
        response["limitations"]["text"],
        response["next_action"]["text"],
    ]
    paragraphs = [
        " ".join(group) for group in (opening, middle, closing) if group
    ]
    return "\n\n".join(paragraphs)


def _usage(response) -> TokenUsage | None:
    metadata = getattr(response, "usage_metadata", None)
    if metadata is None:
        return None
    return TokenUsage(
        prompt_tokens=getattr(metadata, "prompt_token_count", None),
        output_tokens=getattr(metadata, "candidates_token_count", None),
        total_tokens=getattr(metadata, "total_token_count", None),
        thoughts_tokens=getattr(metadata, "thoughts_token_count", None),
    )


def _build_prompt(facts: Mapping) -> str:
    return (
        "Explain the final marketing decision below to the client.\n"
        "Rules:\n"
        "- Describe, never decide: do not change amounts, statuses or limits.\n"
        "- Use only fact keys supplied in the facts JSON below; the response "
        "schema lists exactly the allowed keys.\n"
        "- Copy numeric values, amounts, dates and percentages exactly as they "
        "are written. Never calculate or round a value yourself.\n"
        "- Never invent an identifier, a market, a date or a performance claim.\n"
        "- Never include internal IDs in the prose (case, campaign, scope, "
        "delivery, report, segment, ad-limit or comparison IDs).\n"
        "- Every factual claim must reference the exact supporting fact keys.\n"
        "- If the evidence is insufficient for a section, say so instead of "
        "guessing.\n"
        "- An empty alternatives list is allowed only when the facts have no "
        "alternatives.\n"
        "- Be concise: one or two sentences per claim.\n"
        "\n"
        "Facts (JSON):\n"
        f"{json.dumps(facts, indent=1, ensure_ascii=False)}\n"
    )


def _default_client():
    key = api_key_from_env()
    try:
        from google import genai
    except ImportError as error:  # pragma: no cover - installed here
        raise GeminiConfigError("google-genai is not installed") from error
    return genai.Client(api_key=key)


@dataclass(frozen=True, slots=True)
class ExplanationResult:
    """The text to display and where it came from."""

    text: str
    source: str  # "gemini" | "deterministic"
    usage: TokenUsage | None = None
    error: str | None = None
    problems: tuple[str, ...] = ()
    raw_text: str | None = None


def explain_with_gemini(
    facts: Mapping,
    *,
    client=None,
    model: str | None = None,
) -> ExplanationResult:
    """One optional Gemini call; always returns displayable text.

    On a missing key, an API error, invalid JSON or a failed grounding check,
    the conversational summary is returned with the reason and the raw
    response kept for verbose diagnostics.
    """
    fallback = present_summary(facts)
    if client is None:
        try:
            client = _default_client()
        except GeminiConfigError as error:
            return ExplanationResult(fallback, "deterministic", error=str(error))

    resolved_model = model or model_from_env()
    try:
        response = client.models.generate_content(
            model=resolved_model,
            contents=_build_prompt(facts),
            config={
                "response_mime_type": "application/json",
                "response_json_schema": explanation_schema(_fact_index(facts)),
                "temperature": 0,
            },
        )
    except Exception as error:  # noqa: BLE001 - one attempt, then fall back
        return ExplanationResult(
            fallback, "deterministic", error=f"{type(error).__name__}: {error}"
        )

    usage = _usage(response)
    text = getattr(response, "text", None)
    if not text:
        return ExplanationResult(
            fallback, "deterministic", usage, "Gemini returned an empty response"
        )
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        return ExplanationResult(
            fallback,
            "deterministic",
            usage,
            f"malformed JSON: {error}",
            raw_text=text,
        )
    problems = validate_explanation(payload, facts)
    if problems:
        return ExplanationResult(
            fallback,
            "deterministic",
            usage,
            "grounding check failed",
            problems,
            raw_text=text,
        )
    return ExplanationResult(
        _render_explanation(payload), "gemini", usage, raw_text=text
    )
