
"""Conversation service: natural-language requests through the campaign engine.

The service connects the natural-language layer (discovery, Gemini
interpretation, validation, adaptation) with the deterministic stages
(4A metrics, 4B allocation, 4C presentation):

* conversational: free text, multi-turn state, optional Gemini explanation;
* structured: a supplied JSON interpretation;
* interactive: the free-text harness that keeps the reference case's
  constraints and changes only the question and budget.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

from orchestrate import tools  # noqa: E402
from orchestrate.data import DatasetStore  # noqa: E402
from orchestrate.plan.creative import asks_for_creative  # noqa: E402

from orchestrate.nl.adapter import AdaptationClarification, adapt_case  # noqa: E402
from orchestrate.nl.copywriter import CopyVariant, extract_claims, generate_variant  # noqa: E402
from orchestrate.nl.conversation import (  # noqa: E402
    AMBIGUOUS,
    CHANGE_REQUEST,
    FOLLOW_UP,
    ConversationState,
    classify_message,
    is_constraint_change,
    market_continuation_requested,
    names_other_campaign,
    new_campaign_requested,
    new_advertiser_requested,
    requested_guardrail_limit,
    same_campaign_requested,
    same_market_requested,
)
from orchestrate.nl.discovery import discover_context, render_assumptions, render_context  # noqa: E402
from orchestrate.nl.explainer import (  # noqa: E402
    answer_followup,
    build_fact_sheet,
    deterministic_explanation,
    explain_with_gemini,
)
from orchestrate.nl.gemini import GeminiConfigError, interpret_request  # noqa: E402
from orchestrate.nl.offline import OFFLINE_NOTICE, offline_interpretation  # noqa: E402
from orchestrate.nl.presenter import budget_provenance, describe_context, present_turn  # noqa: E402
from orchestrate.nl.references import brief_support, build_references  # noqa: E402
from orchestrate.nl.validator import validate_interpretation  # noqa: E402


def _concretize_creative(presentation, bundle):
    """Replace generic editing instructions with a grounded copy variant.

    Presentation-only: the decision fields of the row are untouched.
    """
    if not presentation.creative_recommendations:
        return presentation
    recommendation = presentation.creative_recommendations[0]
    if "copy" not in (recommendation.element or "").lower():
        # A video/segment idea is already concrete and grounded; do not
        # replace it with a copy rewrite.
        return presentation
    ad = next(
        (
            candidate
            for candidate in bundle.client_ads
            if candidate.ad_id == recommendation.ad_variant_id
        ),
        None,
    )
    if ad is None:
        return presentation
    claim_set = extract_claims(ad, bundle.brief)
    variant = generate_variant(ad, claim_set, None, None)
    if isinstance(variant, CopyVariant):
        improved = replace(
            recommendation,
            element="advertising copy",
            reference=variant.original,
            proposed_change=variant.rewritten,
            reason=(
                f"{variant.changed[0].capitalize()}."
                if variant.changed
                else "Clearer wording with the same claims."
            ),
            source_id=ad.ad_id,
        )
    else:
        improved = replace(
            recommendation,
            element="current advertising copy",
            proposed_change="Keep the current copy as written.",
            reason=(
                f"{variant.reason}. No unverified claim was added."
            ),
        )
    return replace(
        presentation,
        creative_recommendations=(
            improved,
            *presentation.creative_recommendations[1:],
        ),
    )


def creative_presentation(bundle, metrics, plan, row, *, user_text: str | None = None):
    """Presentation-only 4C row when the user explicitly asked for creative work.

    Stage 4A/4B results are reused unchanged. The question is temporarily
    extended for the Stage 4C call only; the bundle is never mutated and the
    temporary question is never persisted. If the case's own question already
    produced a creative recommendation, that single entry is kept and only its
    text is made concrete (no duplicates).
    """
    if row.creative_recommendations:
        return _concretize_creative(row, bundle)

    parts = [bundle.request.question]
    if user_text:
        parts.append(user_text)
    augmented = "\n\n".join(parts)
    if not asks_for_creative(augmented):
        augmented += "\n\nPropose a creative test."
    presentation_bundle = replace(
        bundle, request=replace(bundle.request, question=augmented)
    )
    presentation = tools.final_row(presentation_bundle, metrics, plan)
    presentation = _concretize_creative(presentation, bundle)
    return replace(
        row,
        creative_recommendations=presentation.creative_recommendations,
        comparisons=presentation.comparisons,
        evidence_refs=presentation.evidence_refs,
    )


def execute_plan(
    store: DatasetStore,
    bundle,
    *,
    creative_requested: bool = False,
    user_text: str | None = None,
):
    """Run Stage 4A -> 4B -> 4C once and return ``(metrics, plan, row)``."""
    metrics = tools.case_metrics(bundle)
    plan = tools.allocation(bundle, metrics)
    row = tools.final_row(bundle, metrics, plan)
    if creative_requested:
        row = creative_presentation(
            bundle, metrics, plan, row, user_text=user_text
        )
    return metrics, plan, row


def run_pipeline(
    store: DatasetStore,
    bundle,
    *,
    verbose: bool = True,
    creative_requested: bool = False,
    user_text: str | None = None,
    explain: bool = False,
    model: str | None = None,
    show_usage: bool = False,
):
    """Run the completed stages and present the recommendation."""
    metrics, plan, row = execute_plan(
        store,
        bundle,
        creative_requested=creative_requested,
        user_text=user_text,
    )
    result = tools.output_record(row)

    if verbose:
        print("\n=== RECOMMENDATION ===")
        print(json.dumps(result, indent=2, default=str))

        print("\n=== ALLOCATION SUMMARY ===")
        print("Allocated:", sum(
            (item.amount_usd for item in plan.allocations), Decimal("0")
        ))
        print("Unallocated:", plan.unallocated_usd)
        print("Allocation entries:", len(plan.allocations))
        print("Evidence:", ", ".join(ref.source_id for ref in row.evidence_refs))
    else:
        facts = build_fact_sheet(bundle, metrics, plan, row)
        if explain:
            explanation = explain_with_gemini(facts, model=model)
            if explanation.usage is not None and show_usage:
                print(
                    "explanation tokens: "
                    f"prompt={explanation.usage.prompt_tokens} "
                    f"output={explanation.usage.output_tokens} "
                    f"total={explanation.usage.total_tokens}",
                    file=sys.stderr,
                )
            if explanation.error is not None:
                print(
                    "(Gemini explanation unavailable: "
                    f"{explanation.error}; showing the deterministic one)"
                )
            print(explanation.text)
        else:
            print(deterministic_explanation(facts))
    return row, plan


def run_structured(store: DatasetStore, args) -> int:
    if args.interpretation == "-":
        payload = json.load(sys.stdin)
    else:
        payload = json.loads(
            Path(args.interpretation).read_text(encoding="utf-8")
        )

    result = validate_interpretation(
        payload, store=store, source_text=args.source_text
    )
    print("\n=== VALIDATION ===")
    for issue in result.issues:
        print(f"[{issue.severity.upper()}] {issue.code}: {issue.message}")
    if not result.ok:
        print("\nClarification needed:", result.clarification_question)
        return 1
    assert result.normalized is not None
    return run_normalized(
        store, result.normalized, args, user_text=args.source_text
    )


def run_normalized(
    store: DatasetStore,
    normalized,
    args,
    *,
    verbose: bool = True,
    user_text: str | None = None,
) -> int:
    """Adapt a validated interpretation and run Stage 4A -> 4B -> 4C."""
    case_id = normalized.reference_case_id
    if case_id is None:
        print("\nClarification needed: the interpretation names no reference case.")
        return 1
    bundle = store.bundle(case_id, source=args.source)

    adaptation = adapt_case(bundle, normalized)
    if isinstance(adaptation, AdaptationClarification):
        print("\nClarification needed:", adaptation.question)
        return 1

    if verbose:
        print("\n=== ADAPTER ===")
        for note in adaptation.notes:
            print("-", note)
        print(f"\nRunning Stage 4A -> 4B -> 4C for {case_id} on the adapted bundle...")

    _, plan = run_pipeline(
        store,
        adaptation.bundle,
        verbose=verbose,
        creative_requested=normalized.creative_requested,
        user_text=user_text,
        explain=args.explain,
        model=args.model,
        show_usage=getattr(args, "show_usage", False),
    )
    if verbose:
        print(
            "\nLimitation: the production rationale does not know about the "
            "adapter's location restriction; the removed scopes are listed above."
        )
        print("Unallocated budget:", plan.unallocated_usd)
    return 0


def interpret_with_discovery(
    text: str,
    store: DatasetStore,
    *,
    source: str = "scored",
    client=None,
    model: str | None = None,
):
    """Discovery first, then Gemini, then validation against the original text.

    Returns ``(discovery, gemini_result, final_validation)``. When discovery
    asks for clarification, no Gemini call is made and the last two are None.
    """
    discovery = discover_context(text, store, source=source)
    if discovery.clarification is not None:
        return discovery, None, None

    augmented = text + "\n\n" + render_context(discovery)
    result = interpret_request(
        augmented, store=store, client=client, model=model
    )
    if result.payload is None:
        return discovery, result, None
    final = validate_interpretation(
        result.payload, store=store, source_text=text
    )
    return discovery, result, final


def _creative_snapshot(row, discovery) -> dict | None:
    """The active creative recommendation, labelled with its market."""
    if not row.creative_recommendations:
        return None
    recommendation = row.creative_recommendations[0]
    return {
        "market": discovery.locations[0] if discovery.locations else None,
        "element": recommendation.element,
        "reference": recommendation.reference,
        "proposed_change": recommendation.proposed_change,
        "reason": recommendation.reason,
    }


def build_conversation_state(
    store: DatasetStore,
    args,
    text: str,
    previous: ConversationState | None = None,
    *,
    client=None,
    offline: bool = False,
) -> ConversationState | None:
    """Run one full turn and return its state, or ``None`` after a failure."""
    hint = None
    location_hint = None

    if previous is not None and (
        same_campaign_requested(text)
        or market_continuation_requested(text, previous, store=store)
    ):
        hint = previous.discovery.campaign_id

    # Retain the previous market only when the user explicitly asks to
    # keep both the same campaign and the same market.
    if (
        previous is not None
        and same_campaign_requested(text)
        and same_market_requested(text)
        and len(previous.discovery.locations) == 1
    ):
        location_hint = previous.discovery.locations[0]

    discovery = discover_context(
        text,
        store,
        source=args.source,
        campaign_hint=hint,
        location_hint=location_hint,
    )
    if discovery.clarification is not None:
        print("Clarification:", discovery.clarification)
        return None

    augmented = text + "\n\n" + render_context(discovery)
    payload = None
    result = None
    if not offline:
        try:
            result = interpret_request(
                augmented, store=store, client=client, model=args.model
            )
        except GeminiConfigError as error:
            if getattr(args, "verbose", False):
                print(f"[gemini] {error}", file=sys.stderr)

    if result is not None and result.payload is not None:
        payload = result.payload
    elif result is not None and not result.recoverable:
        print("Gemini couldn't interpret that request. Please rephrase it.")
        if getattr(args, "verbose", False):
            print(f"[gemini] {result.error}", file=sys.stderr)
        return None
    else:
        if result is not None and getattr(args, "verbose", False):
            print(f"[gemini] {result.error}", file=sys.stderr)
        print(OFFLINE_NOTICE)
        payload = offline_interpretation(store, discovery, text)

    final = validate_interpretation(payload, store=store, source_text=text)
    if not final.ok:
        print("The interpretation did not validate against your original words:")
        for issue in final.issues:
            print(f"[{issue.severity.upper()}] {issue.code}: {issue.message}")
        if final.clarification_question:
            print("Clarification:", final.clarification_question)
        return None
    assert final.normalized is not None
    return _state_from_normalized(
        store, args, text, previous, discovery, final.normalized
    )


def _state_from_normalized(
    store: DatasetStore,
    args,
    text: str,
    previous: ConversationState | None,
    discovery,
    normalized,
    *,
    keep_pending: bool = False,
) -> ConversationState | None:
    """Run the adapted stages for an already validated interpretation."""
    case_id = normalized.reference_case_id
    if case_id is None:
        print("Clarification: the interpretation names no reference case.")
        return None

    bundle = store.bundle(case_id, source=args.source)
    historical_budget = bundle.request.budget_usd
    adaptation = adapt_case(bundle, normalized)
    if isinstance(adaptation, AdaptationClarification):
        print("Clarification:", adaptation.question)
        return None

    metrics, plan, row = execute_plan(
        store,
        adaptation.bundle,
        creative_requested=normalized.creative_requested,
        user_text=text,
    )
    facts = build_fact_sheet(adaptation.bundle, metrics, plan, row)
    references = build_references(adaptation.bundle)
    provenance = budget_provenance(
        historical_budget, normalized.budget_usd, text
    )
    creative_snapshot = _creative_snapshot(row, discovery)
    previous_creative = None
    if previous is not None:
        previous_creative = (
            previous.creative_snapshot or previous.previous_creative
        )
    facts = dict(
        facts,
        budget_provenance={
            "state": provenance.state,
            "applied_usd": str(provenance.applied_usd),
            "historical_usd": str(provenance.historical_usd),
        },
        previous_creative=previous_creative,
        active_market=(discovery.locations[0] if discovery.locations else None),
        pending_clarification=(
            previous.pending_clarification
            if previous is not None and keep_pending
            else None
        ),
        pending_request_text=(
            previous.pending_request_text
            if previous is not None and keep_pending
            else None
        ),
        prior_limit_pct=(
            previous.bundle.request.secondary_limit_pct
            if previous is not None and keep_pending
            else None
        ),
        brief_support=brief_support(
            adaptation.bundle.brief,
            discovery.locations[0] if discovery.locations else None,
            (creative_snapshot or {}).get("reference")
            or (previous_creative or {}).get("reference")
            or "",
        ),
    )
    return ConversationState(
        source=args.source,
        discovery=discovery,
        normalized=normalized,
        bundle=adaptation.bundle,
        metrics=metrics,
        plan=plan,
        row=row,
        facts=facts,
        last_user_message=text,
        historical_budget_usd=historical_budget,
        references=references,
        creative_snapshot=creative_snapshot,
        previous_creative=previous_creative,
        pending_clarification=(
            previous.pending_clarification
            if previous is not None and keep_pending
            else None
        ),
        pending_request_text=(
            previous.pending_request_text
            if previous is not None and keep_pending
            else None
        ),
    )


@dataclass(frozen=True, slots=True)
class TurnResult:
    """The routed outcome of one conversation message."""

    kind: str
    state: ConversationState | None
    message: str | None = None
    pending: str | None = None


def _reevaluate_with_limit(
    store: DatasetStore, args, text: str, state: ConversationState, limit
) -> TurnResult:
    """Re-run the same case with an explicit new guardrail limit.

    Discovery and Gemini are not called: the campaign, case and market come
    from the active state, and the limit is applied by the adapter.
    """
    if limit != limit.to_integral_value() or not (0 <= limit <= 100):
        return TurnResult(
            "constraint_change",
            state,
            "The guardrail limit must be a whole percentage between 0 and "
            "100. Which limit should I use?",
        )
    constraint = state.normalized.secondary_constraint
    metric = (
        constraint[0] if constraint else state.bundle.request.secondary_metric
    )
    operator = (
        constraint[1] if constraint else state.bundle.request.secondary_operator
    )
    normalized = replace(
        state.normalized,
        secondary_constraint=(metric, operator, limit),
    )
    new_state = _state_from_normalized(
        store, args, text, state, state.discovery, normalized, keep_pending=True
    )
    if new_state is None:
        return TurnResult("constraint_change", None)
    return TurnResult("constraint_change", new_state)


def converse_turn(
    store: DatasetStore,
    args,
    text: str,
    state: ConversationState | None,
    *,
    client=None,
    offline: bool = False,
) -> TurnResult:
    """Route one message: follow-up, change request or clarification."""
    if new_campaign_requested(text):
        return TurnResult(
            CHANGE_REQUEST,
            None,
            (
                "I can help plan and optimize campaigns represented in my "
                "existing dataset, but I cannot currently create a completely "
                "new campaign from scratch. I won't substitute an existing "
                "campaign just because the advertiser name matches. "
                "If you'd like, we can use existing campaign data as a "
                "reference instead."
            ),
        )
    kind = classify_message(text, state, store=store)
    if (
        state is not None
        and not new_advertiser_requested(text)
        and is_constraint_change(text)
    ):
        limit = requested_guardrail_limit(text)
        if limit is not None:
            return _reevaluate_with_limit(store, args, text, state, limit)
    if kind == AMBIGUOUS:
        return TurnResult(
            kind,
            state,
            "Do you want an explanation of the last result, or a new plan?",
        )
    if kind == FOLLOW_UP and state is not None:
        return TurnResult(
            kind,
            state,
            answer_followup(
                state.facts,
                text,
                references=getattr(state, "references", None),
            ),
        )
    if (
        state is not None
        and new_advertiser_requested(text)
        and not names_other_campaign(text, state, store)
    ):
        question = "Which advertiser or campaign should I use for this new request?"
        print("Clarification:", question)
        return TurnResult(
            CHANGE_REQUEST,
            replace(
                state,
                pending_clarification=question,
                pending_request_text=text,
                facts={
                    **state.facts,
                    "pending_clarification": question,
                    "pending_request_text": text,
                },
            ),
            pending=question,
        )
    new_state = build_conversation_state(
        store, args, text, state, client=client, offline=offline
    )
    return TurnResult(CHANGE_REQUEST, new_state)


def present_state(state: ConversationState, args) -> None:
    """Show the conversational explanation for a freshly built state."""
    if getattr(args, "explain", False):
        explanation = explain_with_gemini(state.facts, model=args.model)
        _report_explanation_diagnostics(explanation, args)
        if explanation.error is not None and not getattr(args, "verbose", False):
            print(OFFLINE_NOTICE)
        references = getattr(state, "references", None)
        text = references.sanitize(explanation.text) if references else explanation.text
        print(text)
        context = describe_context(state)
        if context:
            print()
            print(references.sanitize(context) if references else context)
    else:
        print(present_turn(state, state.last_user_message))


def _report_explanation_diagnostics(explanation, args) -> None:
    """Token counts and validation internals go to stderr, only on request."""
    if getattr(args, "show_usage", False) and explanation.usage is not None:
        print(
            "tokens: "
            f"prompt={explanation.usage.prompt_tokens} "
            f"output={explanation.usage.output_tokens} "
            f"total={explanation.usage.total_tokens}",
            file=sys.stderr,
        )
    if not getattr(args, "verbose", False):
        return
    if explanation.error:
        print(f"[explanation] {explanation.error}", file=sys.stderr)
    for problem in explanation.problems:
        print(f"[explanation] - {problem}", file=sys.stderr)
    if explanation.raw_text:
        print(f"[explanation] raw response: {explanation.raw_text}", file=sys.stderr)


def run_conversation(store: DatasetStore, args) -> int:
    """Stateful conversation: each turn routes on the previous result."""
    print("Conversational mode. Type a marketing request, or press Enter to exit.")
    state: ConversationState | None = None
    while True:
        try:
            text = input("\n> ").strip()
        except EOFError:
            return 0
        if not text:
            return 0
        turn = converse_turn(
            store, args, text, state, offline=getattr(args, "offline", False)
        )
        state = turn.state
        if turn.message:
            print(turn.message)
        if (
            turn.kind in (CHANGE_REQUEST, "constraint_change")
            and state is not None
            and turn.pending is None
        ):
            present_state(state, args)


def run_interactive(store: DatasetStore, args) -> int:
    case_id = input("Enter a reference case ID (example: case_50): ").strip()
    if case_id not in tools.request_ids(store, source=args.source):
        print("That case ID was not found in the request file.")
        return 1

    base_bundle = store.bundle(case_id, source=args.source)
    base = base_bundle.request

    print("\nReference case loaded.")
    print("Campaign:", base.campaign_id)
    print("Objective:", base.objective)
    print("Success event:", base.success_event)
    print("As-of date:", base.as_of)
    print("Decision deadline:", base.decision_deadline)
    print("Secondary constraint:", base.secondary_metric,
          base.secondary_operator, str(base.secondary_limit_pct) + "%")
    print("Eligible scopes:", sum(scope.eligible for scope in base_bundle.scopes))
    print("\nThese constraints and the reference case's evidence will be inherited.")
    print("Only your question and budget will be changed in this experiment.\n")

    question = input("Type your marketing request in ordinary English:\n> ").strip()
    if not question:
        print("Please enter a request.")
        return 1

    budget_text = input(
        f"Test budget in USD (press Enter to keep ${base.budget_usd}): "
    ).strip()
    try:
        budget = Decimal(budget_text) if budget_text else base.budget_usd
        if not budget.is_finite() or budget < 0:
            raise InvalidOperation
    except InvalidOperation:
        print("Please enter a valid non-negative budget.")
        return 1

    temporary_request = replace(base, question=question, budget_usd=budget)
    temporary_bundle = replace(base_bundle, request=temporary_request)

    print("\nRunning the existing decision pipeline...")
    run_pipeline(store, temporary_bundle)
    print("\nThis is a deterministic experiment, not a general-purpose AI chatbot.")
    print("The English request is passed through; unsupported instructions")
    print("do not automatically change the inherited structured constraints.")
    return 0
