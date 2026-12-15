"""Mocked tests for grounded creative copy generation. No API calls."""

from __future__ import annotations

import json

from orchestrate.data.models import Ad

from orchestrate.nl.copywriter import (
    CopyFailure,
    CopyVariant,
    extract_claims,
    generate_variant,
    stylistic_rewrite,
    validate_variant,
)


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = None


class FakeModels:
    def __init__(self, outcome) -> None:
        self.outcome = outcome
        self.calls = 0

    def generate_content(self, *, model, contents, config):
        self.calls += 1
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return FakeResponse(self.outcome)


class FakeClient:
    def __init__(self, outcome) -> None:
        self.models = FakeModels(outcome)


def ikea(store):
    bundle = store.bundle("case_274")
    ad = next(item for item in bundle.client_ads if item.ad_id == "ad_01")
    return ad, bundle.brief


def claims(store):
    ad, brief = ikea(store)
    return ad, extract_claims(ad, brief)


def variant(claim_set, rewritten, claims_used=None) -> CopyVariant:
    return CopyVariant(
        ad_id=claim_set.ad_id,
        original=claim_set.original_copy,
        rewritten=rewritten,
        changed=("test",),
        why="test",
        test="test",
        claims_used=claims_used if claims_used is not None else claim_set.claims,
        source="gemini",
    )


# 1
def test_ikea_ad_01_claim_extraction(store):
    ad, claim_set = claims(store)
    assert len(claim_set.claims) == 2
    assert "Own an eligible IKEA dresser" in claim_set.claims[0]
    assert "request the free anchoring kit" in claim_set.claims[1]
    assert "dresser" in claim_set.entities
    assert claim_set.cta == "Learn More"
    assert claim_set.allowed_numbers == ()


# 2
def test_valid_deterministic_rewrite(store):
    ad, claim_set = claims(store)
    result = stylistic_rewrite(ad, claim_set)
    assert isinstance(result, CopyVariant)
    assert result.source == "deterministic"
    assert result.original == claim_set.original_copy
    assert result.rewritten.startswith("Need a replacement wall anchor for")
    assert "then request the free anchoring kit" in result.rewritten
    assert validate_variant(result, claim_set) == ()


# 3
def test_valid_mocked_gemini_rewrite(store):
    ad, claim_set = claims(store)
    payload = {
        "rewritten_copy": (
            "Need a replacement wall anchor for your eligible IKEA dresser? "
            "Check your model and request the free anchoring kit."
        ),
        "changed": ["led with the reader's need"],
        "why": "Same facts and the same call to action.",
        "test": "A/B test and switch only if requests per impression rise.",
        "claims_used": list(claim_set.claims),
    }
    result = generate_variant(
        ad, claim_set, FakeClient(json.dumps(payload)), "test-model"
    )
    assert isinstance(result, CopyVariant)
    assert result.source == "gemini"


# 4
def test_invented_discount_is_rejected(store):
    _, claim_set = claims(store)
    problems = validate_variant(variant(claim_set, "Save 20% today. Request the free anchoring kit."), claim_set)
    assert any("20" in problem for problem in problems)


# 5
def test_invented_feature_is_rejected(store):
    _, claim_set = claims(store)
    problems = validate_variant(
        variant(
            claim_set,
            "Check your model and request the free anchoring kit with professional installation.",
        ),
        claim_set,
    )
    assert any("professional" in problem or "installation" in problem for problem in problems)


# 6
def test_guarantee_and_warranty_are_rejected(store):
    _, claim_set = claims(store)
    problems = validate_variant(
        variant(
            claim_set,
            "Check your model and request the free anchoring kit. Guaranteed with a lifetime warranty.",
        ),
        claim_set,
    )
    assert any("unsupported claim" in problem for problem in problems)


# 7
def test_unsupported_performance_claim_is_rejected(store):
    _, claim_set = claims(store)
    problems = validate_variant(
        variant(
            claim_set,
            "Check your model and request the free anchoring kit. This will double your requests.",
        ),
        claim_set,
    )
    assert any("performance prediction" in problem for problem in problems)


# 8
def test_unknown_numerical_claim_is_rejected(store):
    _, claim_set = claims(store)
    problems = validate_variant(
        variant(claim_set, "Request 3 free anchoring kits for your model."), claim_set
    )
    assert any("number '3'" in problem for problem in problems)


# 9
def test_unsupported_claim_span_is_rejected(store):
    _, claim_set = claims(store)
    problems = validate_variant(
        variant(
            claim_set,
            claim_set.original_copy,
            claims_used=("A sentence that is not in the ad.",),
        ),
        claim_set,
    )
    assert any("not in the source" in problem for problem in problems)


# 10
def test_cta_preservation(store):
    _, claim_set = claims(store)
    problems = validate_variant(
        variant(
            claim_set,
            "Need a replacement wall anchor for an eligible IKEA dresser? Check your model.",
        ),
        claim_set,
    )
    assert any("call to action 'request'" in problem for problem in problems)


# 11
def test_maximum_length_is_enforced(store):
    _, claim_set = claims(store)
    long_copy = claim_set.original_copy * 3
    problems = validate_variant(variant(claim_set, long_copy), claim_set)
    assert any("twice the original" in problem for problem in problems)


# 12
def test_fallback_after_invalid_gemini_response(store):
    ad, claim_set = claims(store)
    payload = {
        "rewritten_copy": "Save 50% today and request the kit.",
        "changed": ["x"],
        "why": "x",
        "test": "x",
        "claims_used": list(claim_set.claims),
    }
    result = generate_variant(ad, claim_set, FakeClient(json.dumps(payload)), "m")
    assert isinstance(result, CopyVariant)
    assert result.source == "deterministic"


# 13
def test_fallback_after_api_error(store):
    ad, claim_set = claims(store)
    result = generate_variant(ad, claim_set, FakeClient(RuntimeError("boom")), "m")
    assert isinstance(result, CopyVariant)
    assert result.source == "deterministic"


# 14
def test_insufficient_source_evidence(store):
    ad = Ad(
        ad_id="ad_empty",
        campaign_id="campaign_01",
        ad_copy="",
        cta="Learn More",
        media_path="media/x.jpg",
        ad_source="campaign",
        brand="IKEA",
    )
    brief = store.briefs.get("campaign_01")
    claim_set = extract_claims(ad, brief)
    result = stylistic_rewrite(ad, claim_set)
    assert isinstance(result, CopyFailure)
    assert "no advertising copy" in result.reason
