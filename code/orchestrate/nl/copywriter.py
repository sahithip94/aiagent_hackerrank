"""Grounded creative copy generation for the experimental agent.

The original advertisement and its campaign brief are the only authoritative
sources. A rewrite is accepted only when it keeps the original meaning, keeps
the call to action, adds no number that is not in the source, avoids banned
claim categories, introduces no unsupported term, and cites exact source spans.

``generate_variant`` makes at most one Gemini attempt and falls back to the
deterministic :func:`stylistic_rewrite` on any error or validation failure. The
result is presentation-only and never influences allocation.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from orchestrate.data.models import Ad, CampaignBrief

COPY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["rewritten_copy", "changed", "why", "test", "claims_used"],
    "properties": {
        "rewritten_copy": {"type": "string"},
        "changed": {"type": "array", "items": {"type": "string"}},
        "why": {"type": "string"},
        "test": {"type": "string"},
        "claims_used": {"type": "array", "items": {"type": "string"}},
    },
}


@dataclass(frozen=True, slots=True)
class ClaimSet:
    """What the source copy and brief actually support."""

    ad_id: str
    original_copy: str
    cta: str | None
    market: str | None
    sentences: tuple[str, ...]
    claims: tuple[str, ...]
    entities: tuple[str, ...]
    allowed_numbers: tuple[str, ...]
    brief_claims: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CopyVariant:
    """A proposed rewrite with traceability back to the source."""

    ad_id: str
    original: str
    rewritten: str
    changed: tuple[str, ...]
    why: str
    test: str
    claims_used: tuple[str, ...]
    source: str  # "gemini" | "deterministic"


@dataclass(frozen=True, slots=True)
class CopyFailure:
    """No safe rewrite exists, or generation failed and the fallback failed."""

    ad_id: str
    reason: str
    problems: tuple[str, ...] = ()


_STOP = set(
    "a an the and or of to in on for with your you our we it its is are be as "
    "at by from that this these those if then than so".split()
)
_PARAPHRASE = set(
    "then before after now just also still own need wants want get got make "
    "keep helps help home homes safer safe".split()
)
_ACTION_WORDS = (
    "check", "request", "learn", "get", "order", "shop", "download", "start",
    "try", "see", "view", "install", "claim", "submit", "call",
)
_BANNED = re.compile(
    r"\b(guarantee[ds]?|warrant(?:y|ies)|certified|safest|best|#1|number one|"
    r"ultimate|perfect|discount|sale|price|cheapest|same-day|professional|"
    r"risk-free)\b",
    re.I,
)
_PERFORMANCE = re.compile(
    r"\b(will|boost|double|triple|increase|maximi[sz]e|convert more|drive more|"
    r"more (?:orders|sales|requests|installs|clicks))\b",
    re.I,
)
_ABSOLUTE_SAFETY = re.compile(
    r"\b(prevent (?:accidents|injury|injuries)|childproof|certified safe|"
    r"will keep .{0,30} safe)\b",
    re.I,
)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _tokens(text: str | None) -> list[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def _sentences(text: str | None) -> tuple[str, ...]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", (text or "").strip())
    return tuple(part.strip() for part in parts if part.strip())


def extract_claims(ad: Ad, brief: CampaignBrief) -> ClaimSet:
    """Collect the source sentences, entities and allowed numbers."""
    brief_text = " ".join(
        part for part in (brief.about, brief.qualifying_outcome) if part
    )
    sentences = _sentences(ad.ad_copy)
    return ClaimSet(
        ad_id=ad.ad_id,
        original_copy=(ad.ad_copy or "").strip(),
        cta=ad.cta,
        market=None,
        sentences=sentences,
        claims=sentences,
        entities=tuple(
            sorted({token for token in _tokens(ad.ad_copy) if token.isalpha() and len(token) > 3})
        ),
        allowed_numbers=tuple(
            sorted(set(_NUMBER.findall((ad.ad_copy or "") + " " + brief_text)))
        ),
        brief_claims=_sentences(brief_text),
    )


def build_copy_prompt(ad: Ad, claim_set: ClaimSet, market: str) -> str:
    """Prompt for one rewrite. Only copy, CTA, brief claims and market go in."""
    return (
        "Rewrite the advertisement copy below.\n"
        f"Original copy: {claim_set.original_copy}\n"
        f"CTA: {claim_set.cta}\n"
        f"Market: {market}\n"
        f"Campaign brief claims: {' '.join(claim_set.brief_claims)}\n"
        "Rules:\n"
        "- Preserve the original meaning and the call to action.\n"
        "- One or two sentences, no longer than twice the original copy.\n"
        "- Add no price, discount, product feature, delivery or installation "
        "promise, guarantee, warranty, certification, absolute safety claim, "
        "superlative or performance prediction.\n"
        "- Add no number that is not in the source.\n"
        "- claims_used must contain exact spans from the original copy.\n"
    )


def validate_variant(variant: CopyVariant, claim_set: ClaimSet) -> tuple[str, ...]:
    """Return every grounding problem; empty means the rewrite is usable."""
    problems: list[str] = []
    rewritten = variant.rewritten.strip()
    if not rewritten:
        return ("the rewrite is empty",)

    sentences = _sentences(rewritten)
    if not 1 <= len(sentences) <= 2:
        problems.append(f"expected 1-2 sentences, found {len(sentences)}")
    if len(rewritten) > 2 * len(claim_set.original_copy):
        problems.append("the rewrite is longer than twice the original copy")

    if not variant.claims_used:
        problems.append("claims_used is empty")
    for span in variant.claims_used:
        if span not in claim_set.original_copy:
            problems.append(f"claims_used span is not in the source: {span!r}")

    for number in set(_NUMBER.findall(rewritten)):
        if number not in claim_set.allowed_numbers:
            problems.append(f"number {number!r} is not in the source")

    for pattern, label in (
        (_BANNED, "unsupported claim"),
        (_PERFORMANCE, "performance prediction"),
        (_ABSOLUTE_SAFETY, "absolute safety claim"),
    ):
        match = pattern.search(rewritten)
        if match:
            problems.append(f"{label}: {match.group(0)!r}")

    source_vocabulary = (
        set(_tokens(claim_set.original_copy))
        | set(_tokens(" ".join(claim_set.brief_claims)))
        | set(_tokens(claim_set.cta))
        | _PARAPHRASE
    )
    for token in sorted(set(_tokens(rewritten)) - source_vocabulary):
        if token.isalpha() and len(token) > 3:
            problems.append(f"term {token!r} is not supported by the source")

    original_tokens = set(_tokens(claim_set.original_copy))
    rewritten_tokens = set(_tokens(rewritten))
    for action in _ACTION_WORDS:
        if action in original_tokens and action not in rewritten_tokens:
            problems.append(f"the call to action {action!r} was dropped")

    for span in variant.claims_used:
        distinctive = [
            token for token in _tokens(span) if token not in _STOP and len(token) > 3
        ]
        if distinctive and not any(token in rewritten_tokens for token in distinctive):
            problems.append(f"the cited claim is not reflected: {span!r}")

    return tuple(dict.fromkeys(problems))


def stylistic_rewrite(ad: Ad, claim_set: ClaimSet) -> CopyVariant | CopyFailure:
    """A deterministic rewrite that only changes style, never claims."""
    copy = claim_set.original_copy
    if not copy:
        return CopyFailure(ad.ad_id, "no advertising copy is available")

    rewritten = copy
    changed: list[str] = []

    match = re.match(
        r"(?P<lead>Own|Have|Got)\s+(?P<object>.+?)\s+and\s+need\s+"
        r"(?P<need>.+?)\?\s*(?P<rest>.*)$",
        rewritten,
        re.I,
    )
    if match:
        rewritten = (
            f"Need {match.group('need')} for {match.group('object')}? "
            f"{match.group('rest')}"
        ).strip()
        changed.append("turned the ownership statement into the reader's need")
    if " and request " in rewritten:
        rewritten = rewritten.replace(" and request ", ", then request ", 1)
        changed.append("linked the check and the request with 'then'")
    if not changed and rewritten and rewritten[-1] not in ".!?":
        rewritten += "."
        changed.append("added terminal punctuation")

    if not changed or rewritten == copy:
        return CopyFailure(
            ad.ad_id,
            "the source copy does not support a substantive improvement",
        )

    variant = CopyVariant(
        ad_id=ad.ad_id,
        original=copy,
        rewritten=rewritten,
        changed=tuple(changed),
        why=(
            "Uses only the facts already present in the advertisement and "
            "keeps the same call to action."
        ),
        test=(
            "A/B test the current copy against this variant and switch only if "
            "kit requests per impression rise while the campaign's rejection-rate "
            "guardrail stays within its limit."
        ),
        claims_used=claim_set.claims,
        source="deterministic",
    )
    problems = validate_variant(variant, claim_set)
    if problems:
        return CopyFailure(
            ad.ad_id, "the deterministic rewrite did not pass validation", problems
        )
    return variant


def generate_variant(
    ad: Ad,
    claim_set: ClaimSet,
    client=None,
    model: str | None = None,
) -> CopyVariant | CopyFailure:
    """One Gemini attempt, validated; deterministic fallback otherwise."""
    if client is None:
        return stylistic_rewrite(ad, claim_set)

    from orchestrate.nl.gemini import model_from_env

    prompt = build_copy_prompt(
        ad, claim_set, claim_set.market or "the requested market"
    )
    try:
        response = client.models.generate_content(
            model=model or model_from_env(),
            contents=prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": COPY_SCHEMA,
                "temperature": 0,
            },
        )
    except Exception as error:  # noqa: BLE001 - one attempt, then fall back
        fallback = stylistic_rewrite(ad, claim_set)
        if isinstance(fallback, CopyVariant):
            return fallback
        return CopyFailure(
            ad.ad_id,
            f"Gemini failed ({type(error).__name__}: {error}) and no safe rewrite exists",
            fallback.problems,
        )

    text = getattr(response, "text", None)
    if not text:
        return stylistic_rewrite(ad, claim_set)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return stylistic_rewrite(ad, claim_set)
    if not isinstance(payload, dict):
        return stylistic_rewrite(ad, claim_set)

    variant = CopyVariant(
        ad_id=ad.ad_id,
        original=claim_set.original_copy,
        rewritten=str(payload.get("rewritten_copy") or ""),
        changed=tuple(str(item) for item in payload.get("changed") or ()),
        why=str(payload.get("why") or ""),
        test=str(payload.get("test") or ""),
        claims_used=tuple(str(item) for item in payload.get("claims_used") or ()),
        source="gemini",
    )
    if validate_variant(variant, claim_set):
        return stylistic_rewrite(ad, claim_set)
    return variant
