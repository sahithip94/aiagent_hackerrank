"""Unit tests for the strict option-plan parser and chooser."""

from __future__ import annotations

from decimal import Decimal

from orchestrate.allocation.options import UnparsedOptionPlan, parse_option_plan
from orchestrate.allocation.policy import choose_option
from orchestrate.data.models import CaseScope
from orchestrate.metrics.models import PairKey

QUESTION = (
    "Build tomorrow's rollout with $120 available. The signed media plan "
    "offers three fixed booking options. Seattle video: spend $60 on ad_1 in "
    "Seattle for 12 qualifying orders from 20 installs with 3 expected "
    "uninstalls. Boston text: spend $60 on ad_2 in Boston for 8 qualifying "
    "orders from 20 installs with 1 expected uninstall. Two-market bundle: "
    "spend $42 on Seattle ad_1 for 10 qualifying orders and $58 on Boston "
    "ad_2 for 7. The bundle projects 1 uninstall from 12 Seattle installs and "
    "1 from 18 Boston installs. Buy each option at most once. The bundle "
    "overlaps both standalone buys. Apply the 10% secondary limit to the "
    "rollout using its combined projected uninstall and install counts."
)


def scope(scope_id: str, region: str, cap: str = "100") -> CaseScope:
    return CaseScope(
        scope_id=scope_id,
        case_id="case_x",
        country="US",
        region=region,
        audience="audience",
        platform="web",
        channel="feed",
        device=None,
        os=None,
        language=None,
        age_band=None,
        eligible=True,
        max_spend_usd=Decimal(cap),
    )


SCOPES = (scope("scope_s", "Seattle", "80"), scope("scope_b", "Boston", "64"))
PAIRS = frozenset({("ad_1", "scope_s"), ("ad_2", "scope_b")})
ADS = frozenset({"ad_1", "ad_2"})


def parse(question: str = QUESTION, *, scopes=SCOPES, ads=ADS, pairs=PAIRS):
    return parse_option_plan(
        question,
        scopes=scopes,
        client_ad_ids=ads,
        candidate_pairs=pairs,
    )


def test_template_parses():
    plan = parse()
    assert not isinstance(plan, UnparsedOptionPlan)
    assert plan.budget_usd == Decimal("120")
    assert plan.rollout_limit_pct == 10
    assert plan.market_limit_pct is None
    assert [option.name for option in plan.options] == [
        "Seattle video",
        "Boston text",
        "Two-market bundle",
    ]
    assert plan.scope_for("Seattle") == "scope_s"
    assert plan.scope_for("Boston") == "scope_b"


def test_subset_selection_uses_combined_rollout_limit():
    plan = parse()
    choice, _ = choose_option(
        plan,
        budget=Decimal("120"),
        ad_caps={PairKey("ad_1", "scope_s"): Decimal("62"), PairKey("ad_2", "scope_b"): None},
        scope_caps={"scope_s": Decimal("80"), "scope_b": Decimal("64")},
    )
    assert choice is not None
    assert choice.names == ("Boston text", "Seattle video")
    assert choice.orders == 20
    assert choice.spend_usd == Decimal("120")
    assert choice.rollout_rate == Decimal("10")


def test_per_market_cap_changes_the_choice():
    plan = parse(
        QUESTION
        + " There is also a 12% uninstall cap in every funded market."
    )
    assert plan.market_limit_pct == 12
    choice, _ = choose_option(
        plan,
        budget=Decimal("120"),
        ad_caps={PairKey("ad_1", "scope_s"): Decimal("62"), PairKey("ad_2", "scope_b"): None},
        scope_caps={"scope_s": Decimal("80"), "scope_b": Decimal("64")},
    )
    assert choice is not None
    assert choice.names == ("Two-market bundle",)
    assert choice.spend_usd == Decimal("100")


def test_ambiguous_city_mapping_is_an_explicit_failure():
    result = parse(scopes=(scope("scope_s1", "Seattle"), scope("scope_s2", "Seattle"), scope("scope_b", "Boston")))
    assert isinstance(result, UnparsedOptionPlan)
    assert "Seattle" in result.reason


def test_missing_clause_is_an_explicit_failure():
    result = parse(QUESTION.replace("Boston text: spend", "Boston text: invested"))
    assert isinstance(result, UnparsedOptionPlan)


def test_unknown_ad_or_pair_is_an_explicit_failure():
    assert isinstance(parse(ads=frozenset({"ad_2"})), UnparsedOptionPlan)
    assert isinstance(parse(pairs=frozenset({("ad_1", "scope_s")})), UnparsedOptionPlan)
