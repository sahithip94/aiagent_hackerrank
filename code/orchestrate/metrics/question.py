"""Strict parsers for the request text.

The question is a real input for a minority of requests: 6 per-unit
contribution cases, 10 full-budget projection cases and 2 fixed-option plans.
The grammar is narrow and repeated, so this module implements only verified
templates and reports an explicit failure otherwise. It never guesses a
default.

Facts that shaped the grammar
----------------------------
* Per-unit terms are written in a coordinated form::

      The signed contribution terms ... are $22 per qualifying unit for
      ad_09 and $25 for ad_11.

  The second amount inherits "per qualifying unit". A regex that requires the
  phrase before every amount captures only the first term.
* The 10 option-plan questions say "booking options" and "Buy each option at
  most once"; they do not define a per-pair value.
* The 10 audited-share questions say "at least X%", and X always equals the
  request's ``secondary_limit_pct`` in the current data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

_USD = r"\$([0-9][0-9,]*(?:\.[0-9]+)?)"
_TERM = re.compile(_USD + r"(?:\s+per\s+qualifying\s+unit)?\s+for\s+(ad_\d+)", re.I)
_TERMS_SENTENCE = re.compile(r"The signed contribution terms[^.]*\.", re.I)
_ROUND_DOWN = re.compile(
    r"round(?:ing)?\s+(?:the\s+projected\s+count\s+)?down", re.I
)
_OPTION_PLAN = re.compile(r"booking options?|buy each option", re.I)
_AT_LEAST = re.compile(r"at least\s+(\d+)%", re.I)


@dataclass(frozen=True, slots=True)
class UnitTerms:
    """Signed contribution per qualifying unit, keyed by ad ID."""

    terms: tuple[tuple[str, Decimal], ...]

    def for_ad(self, ad_id: str) -> Decimal | None:
        for candidate, amount in self.terms:
            if candidate == ad_id:
                return amount
        return None


@dataclass(frozen=True, slots=True)
class QuestionFacts:
    """Everything Stage 4A reads out of one question."""

    unit_terms: UnitTerms | None
    unit_terms_error: str | None
    projects_round_down: bool
    option_plan: bool
    audit_deferral: bool
    at_least_pct: int | None


def parse_unit_terms(question: str) -> UnitTerms:
    """Parse the coordinated per-unit contribution sentence.

    Raises ``ValueError`` when the sentence or at least one term is missing.
    """
    sentence = _TERMS_SENTENCE.search(question)
    if sentence is None:
        raise ValueError("no 'signed contribution terms' sentence")
    terms: list[tuple[str, Decimal]] = []
    for match in _TERM.finditer(sentence.group(0)):
        amount = Decimal(match.group(1).replace(",", ""))
        ad_id = match.group(2)
        if all(ad_id != existing for existing, _ in terms):
            terms.append((ad_id, amount))
    if not terms:
        raise ValueError("no '$amount ... for ad_N' term in the sentence")
    return UnitTerms(terms=tuple(terms))


def parse_question(question: str) -> QuestionFacts:
    """Extract the supported question facts without raising."""
    try:
        unit_terms = parse_unit_terms(question)
        unit_error = None
    except ValueError as exc:
        unit_terms = None
        unit_error = str(exc)
    at_least = _AT_LEAST.search(question)
    return QuestionFacts(
        unit_terms=unit_terms,
        unit_terms_error=unit_error,
        projects_round_down=bool(_ROUND_DOWN.search(question)),
        option_plan=bool(_OPTION_PLAN.search(question)),
        audit_deferral=(
            "latest audit is pending" in question.lower()
            and "defer" in question.lower()
        ),
        at_least_pct=int(at_least.group(1)) if at_least else None,
    )
