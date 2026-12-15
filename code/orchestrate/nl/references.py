"""Human-readable references for internal dataset identifiers.

The conversational layer must never expose raw IDs such as ``ad_01``,
``scope_54`` or ``case_274``. This module builds descriptions from the actual
records and provides a final sanitiser so even model-generated prose cannot
leak an identifier.

Internal IDs stay on the decision records, traces and diagnostics; only the
rendered text changes.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from orchestrate.data.bundle import CaseBundle
from orchestrate.data.models import Ad

_INTERNAL_ID = re.compile(
    r"\b(?:ad|case|campaign|scope|delivery|outcome-report|secondary-report|"
    r"video-segment|ad-limit|ab-test)_\d+\b"
)

_NEUTRAL = {
    "ad": "the advertisement",
    "campaign": "the campaign",
    "scope": "the placement",
    "delivery": "advertising delivery evidence",
    "case": "the historical case",
    "outcome-report": "qualifying outcome evidence",
    "secondary-report": "guardrail evidence",
    "video-segment": "video segment evidence",
    "ad-limit": "spend-limit evidence",
    "ab-test": "A/B comparison evidence",
}


def _family(source_id: str) -> str:
    return source_id.rsplit("_", 1)[0] if "_" in source_id else source_id


def _copy_gist(copy: str | None, limit: int = 60) -> str:
    if not copy:
        return ""
    first = re.split(r"(?<=[.!?])\s+|\n", copy.strip())[0].strip()
    if len(first) > limit:
        first = first[: limit - 1].rstrip() + "\u2026"
    return first


def describe_ad(ad: Ad, market: str | None = None) -> str:
    """A concise description from brand, copy, CTA and market.

    Two ads with identical content get identical descriptions: no distinction
    is invented.
    """
    brand = ad.brand or "Advertiser"
    where = f" in {market}" if market else ""
    gist = _copy_gist(ad.ad_copy)
    cta = f" (CTA: {ad.cta})" if ad.cta else ""
    if gist:
        return f"{brand} advertisement{where}: \u201c{gist}\u201d{cta}"
    return f"{brand} advertisement{where}{cta}"


@dataclass(frozen=True, slots=True)
class ReferenceIndex:
    """Internal ID -> user-facing description, plus the final sanitiser."""

    ads: dict[str, str]
    scopes: dict[str, str]
    deliveries: dict[str, str]
    cases: dict[str, str]
    campaigns: dict[str, str]
    short_ads: dict[str, str] | None = None

    def resolve(self, source_id: str) -> str:
        family = _family(source_id)
        table = {
            "ad": self.ads,
            "scope": self.scopes,
            "delivery": self.deliveries,
            "case": self.cases,
            "campaign": self.campaigns,
        }.get(family)
        if table is not None and source_id in table:
            return table[source_id]
        return _NEUTRAL.get(family, "supporting record")

    def resolve_short(self, source_id: str) -> str:
        """A concise label for prose; the full reference stays available."""
        if self.short_ads and source_id in self.short_ads:
            return self.short_ads[source_id]
        return self.resolve(source_id)

    def sanitize(self, text: str) -> str:
        """Replace every internal identifier with a description."""
        if not text:
            return text
        return _INTERNAL_ID.sub(lambda match: self.resolve_short(match.group(0)), text)


_VERB_STOP = frozenset(
    "own need check request get make keep start here looking look helps help "
    "want wants show find use try see".split()
)
_WORD_STOP = frozenset(
    "a an the and or of to in on for with your you our we it its is are be as "
    "at by from that this these those if then than so".split()
)


def _topic(copy: str | None) -> str:
    """A short, grounded topic phrase from the copy itself."""
    tokens = [
        token
        for token in re.findall(r"[a-z0-9]+", (copy or "").lower())
        if token not in _WORD_STOP and token not in _VERB_STOP and len(token) > 2
    ]
    if not tokens:
        return ""
    bigrams = [f"{a} {b}" for a, b in zip(tokens, tokens[1:])]
    repeated = [phrase for phrase, count in Counter(bigrams).items() if count > 1]
    if repeated:
        return max(repeated, key=lambda phrase: (len(phrase), phrase))
    distinct: list[str] = []
    for token in reversed(tokens):
        if token not in distinct:
            distinct.append(token)
        if len(distinct) == 3:
            break
    return " ".join(reversed(distinct))


def describe_ad_short(ad: Ad) -> str:
    """``IKEA's free anchoring kit ad`` - concise and grounded in the copy."""
    brand = ad.brand or "Advertiser"
    topic = _topic(ad.ad_copy)
    return f"{brand}'s {topic} ad" if topic else f"{brand} ad"


def brief_support(
    brief, market: str | None, creative_text: str | None
) -> dict:
    """Whether the campaign brief covers a market and a creative message.

    This is brief-level support, not market performance evidence.
    """
    brief_text = " ".join(
        part for part in (brief.about, brief.qualifying_outcome) if part
    )
    brief_tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", brief_text.lower())
        if len(token) > 3 and token not in (_WORD_STOP | _VERB_STOP)
    }
    creative_tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", (creative_text or "").lower())
        if len(token) > 3 and token not in (_WORD_STOP | _VERB_STOP)
    }
    shared = sorted(creative_tokens & brief_tokens)
    return {
        "market": market,
        "market_supported": bool(market)
        and market.strip().casefold() in brief_text.casefold(),
        "creative_supported": len(shared) >= 2,
        "shared_terms": tuple(shared),
    }


def build_references(bundle: CaseBundle) -> ReferenceIndex:
    """Build descriptions from one case bundle's actual records."""
    scopes = {
        scope.scope_id: f"{scope.region or scope.country} placement"
        for scope in bundle.scopes
    }
    by_scope = {scope.scope_id: scope for scope in bundle.scopes}
    deliveries = {}
    for delivery in bundle.client_deliveries:
        scope = by_scope.get(delivery.scope_id)
        market = (scope.region or scope.country) if scope else "the requested market"
        deliveries[delivery.delivery_id] = (
            f"advertising delivery in {market} on {delivery.delivery_date.isoformat()}"
        )
    brand = bundle.brief.title.split("\u00b7")[0].strip()
    return ReferenceIndex(
        ads={ad.ad_id: describe_ad(ad) for ad in bundle.ads},
        scopes=scopes,
        deliveries=deliveries,
        cases={
            bundle.request.case_id: (
                "the most recent compatible historical case "
                f"(reporting cutoff {bundle.request.as_of.isoformat()})"
            )
        },
        campaigns={bundle.request.campaign_id: f"{brand} campaign"},
        short_ads={ad.ad_id: describe_ad_short(ad) for ad in bundle.ads},
    )
