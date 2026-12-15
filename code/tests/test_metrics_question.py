"""Unit tests for the strict question parsers."""

from __future__ import annotations

from decimal import Decimal

import pytest

from orchestrate.metrics.question import parse_question, parse_unit_terms

COORDINATED = (
    "The signed contribution terms published and effective on 2026-12-15 are "
    "$22 per qualifying unit for ad_09 and $25 for ad_11."
)


def test_coordinated_terms_inherit_the_unit_phrase():
    terms = parse_unit_terms(COORDINATED)
    assert terms.for_ad("ad_09") == Decimal("22")
    assert terms.for_ad("ad_11") == Decimal("25")
    assert terms.for_ad("ad_12") is None


def test_repeated_unit_phrase_also_parses():
    terms = parse_unit_terms(
        "The signed contribution terms are $22 per qualifying unit for ad_09 "
        "and $25 per qualifying unit for ad_11."
    )
    assert terms.for_ad("ad_11") == Decimal("25")


def test_missing_terms_sentence_is_an_explicit_failure():
    with pytest.raises(ValueError):
        parse_unit_terms("We can run one more $125 block. Which product should lead?")


def test_parse_question_reports_failure_instead_of_guessing():
    facts = parse_question("Which product should lead?")
    assert facts.unit_terms is None
    assert facts.unit_terms_error is not None
    assert facts.projects_round_down is False
    assert facts.option_plan is False


def test_round_down_detection_covers_both_templates():
    assert parse_question("Round the projected count down.").projects_round_down
    assert parse_question(
        "multiply by historical outcomes and rounding down"
    ).projects_round_down


def test_option_plan_detection():
    question = (
        "The signed media plan offers three fixed booking options. "
        "Buy each option at most once."
    )
    assert parse_question(question).option_plan is True


def test_at_least_and_deferral_detection():
    facts = parse_question(
        "The audited rate must be at least 88%. If the latest audit is pending, "
        "defer that ad and use the settled alternative."
    )
    assert facts.at_least_pct == 88
    assert facts.audit_deferral is True
