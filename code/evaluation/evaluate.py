"""Independent evaluator for the 500 scored campaign plans.

Official checks (from ``problem_statement.md`` and ``output_json.md``)
----------------------------------------------------------------------
* one row per scored request, exact contract header;
* every ``_json`` cell is a JSON array of objects with the required fields;
* ``sum(allocations) + unallocated == request budget``;
* every plan uses eligible client ads and scopes;
* pending/undefined values are ``null`` and measured zeros are ``0``;
* everything is based on evidence available by ``as_of``;
* creative recommendations, comparison findings/proposals, citations and
  rationale follow from the evidence.

Additional checks (our interpretation, marked ``additional`` in each result)
-----------------------------------------------------------------------------
* ``decision_metrics_json`` covers exactly the candidate pairs (as the sample
  answers do), with independently recomputed values and statuses;
* ad caps and shared scope caps are respected, and a funded pair has a passing
  guardrail;
* every cited source ID belongs to the case and is visible at cutoff;
* creative references to video segments fall inside the segment's timestamps;
* the rationale names every funded ad and the unallocated amount.

Independence
------------
This module reads the dataset through the Stage 3 data layer (retrieval, not
decision logic) and re-implements candidate selection, snapshot selection,
pooling, metric arithmetic, cap selection, budget checks and guardrail checks
itself. It never calls ``build_case_metrics`` or ``build_allocation``.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from pathlib import Path

# Running ``py code/evaluation/evaluate.py`` puts this directory on sys.path,
# not ``code/``. Make the solution package importable from the script itself.
_CODE_ROOT = Path(__file__).resolve().parents[1]
if str(_CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(_CODE_ROOT))

from orchestrate.data.models import AdLimit, Delivery  # noqa: E402
from orchestrate.data.store import DatasetStore  # noqa: E402
from orchestrate.plan.row import HEADER  # noqa: E402

PASS = "pass"
FAIL = "fail"
WARN = "warn"
INFO = "info"

OFFICIAL = "official"
ADDITIONAL = "additional"

JSON_COLUMNS = (
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
)

CONFIRMED = "confirmed"
PENDING = "pending"
UNAVAILABLE = "unavailable"
PROJECTED = "projected"

_TWO_PLACES = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Check:
    """One evaluation step and its result."""

    step: str
    status: str
    detail: str
    origin: str = ADDITIONAL


@dataclass(frozen=True, slots=True)
class Verdict:
    """One verdict for one scored case."""

    case_id: str
    status: str
    reason: str
    checks: tuple[Check, ...]

    @property
    def failures(self) -> tuple[Check, ...]:
        return tuple(check for check in self.checks if check.status == FAIL)


@dataclass(frozen=True, slots=True)
class EvaluationRun:
    """All verdicts plus file-level coverage checks."""

    verdicts: tuple[Verdict, ...]
    coverage: tuple[Check, ...]

    @property
    def passed(self) -> int:
        return sum(1 for verdict in self.verdicts if verdict.status == PASS)

    @property
    def failed(self) -> int:
        return sum(1 for verdict in self.verdicts if verdict.status == FAIL)


@dataclass(frozen=True, slots=True)
class PairEvidence:
    """Independently recomputed evidence for one candidate pair."""

    spend_usd: Decimal
    count: int | None
    outcome_pending: bool
    outcome_missing: bool
    settled_subtotal: int
    sec_numerator: int
    sec_denominator: int
    sec_pending: bool
    sec_missing: bool


# ---------------------------------------------------------------------------
# Small exact helpers
# ---------------------------------------------------------------------------


def _dec(value) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _q2(value: Decimal) -> Decimal:
    rounded = value.quantize(_TWO_PLACES, rounding=ROUND_HALF_EVEN)
    return Decimal("0.00") if rounded == 0 else rounded


def _pair_key(entry: dict) -> tuple[str, str]:
    scope = entry.get("scope") or {}
    return (entry.get("ad_variant_id"), scope.get("scope_id"))


def _label(key: tuple[str, str]) -> str:
    return f"{key[0]}/{key[1]}"


def _quality_reason(definition: str | None) -> str | None:
    """Narrow independent quality screen: overlapping exports only."""
    text = (definition or "").lower()
    if "rolling" in text and "14-day" in text:
        return "rolling 14-day export"
    if "repeated household" in text:
        return "repeated household export"
    return None


# ---------------------------------------------------------------------------
# Independent reconstruction from the bundle
# ---------------------------------------------------------------------------


def _candidate_pairs(bundle) -> dict[tuple[str, str], tuple[Delivery, ...]]:
    request = bundle.request
    eligible = {scope.scope_id for scope in bundle.scopes if scope.eligible}
    client_ads = {
        ad.ad_id for ad in bundle.client_ads if ad.ad_source == "campaign"
    }
    grouped: dict[tuple[str, str], list[Delivery]] = defaultdict(list)
    for delivery in bundle.client_deliveries:
        if delivery.delivery_date > request.as_of:
            continue
        if delivery.scope_id not in eligible or delivery.ad_id not in client_ads:
            continue
        grouped[(delivery.ad_id, delivery.scope_id)].append(delivery)
    return {key: tuple(value) for key, value in grouped.items()}


def _latest_outcome(bundle, delivery_id: str):
    request = bundle.request
    rows = [
        report
        for report in bundle.outcome_reports
        if report.delivery_id == delivery_id
        and report.event == request.success_event
        and report.stage == "outcome"
        and report.reported_on <= request.as_of
        and _quality_reason(report.measurement_definition) is None
    ]
    return max(rows, key=lambda row: (row.reported_on, row.report_id)) if rows else None


def _latest_secondary(bundle, delivery_id: str):
    request = bundle.request
    rows = [
        report
        for report in bundle.secondary_reports
        if report.delivery_id == delivery_id
        and report.metric == request.secondary_metric
        and report.reported_on <= request.as_of
    ]
    return max(rows, key=lambda row: (row.reported_on, row.report_id)) if rows else None


def _recompute_pair(bundle, deliveries: tuple[Delivery, ...]) -> PairEvidence:
    spend = sum((delivery.spend_usd for delivery in deliveries), Decimal("0"))
    counts: list[int] = []
    pending = False
    missing = False
    for delivery in deliveries:
        latest = _latest_outcome(bundle, delivery.delivery_id)
        if latest is None:
            missing = True
        elif latest.count is None:
            pending = True
        else:
            counts.append(latest.count)

    sec_num = 0
    sec_den = 0
    sec_pending = False
    sec_missing = False
    for delivery in deliveries:
        latest = _latest_secondary(bundle, delivery.delivery_id)
        if latest is None:
            sec_missing = True
        elif latest.numerator is None:
            sec_pending = True
        else:
            sec_num += latest.numerator
            sec_den += latest.denominator

    return PairEvidence(
        spend_usd=spend,
        count=None if pending or missing else sum(counts),
        outcome_pending=pending,
        outcome_missing=missing,
        settled_subtotal=sum(counts),
        sec_numerator=sec_num,
        sec_denominator=sec_den,
        sec_pending=sec_pending,
        sec_missing=sec_missing,
    )


_UNIT_SENTENCE = re.compile(r"The signed contribution terms[^.]*\.", re.I)
_UNIT_TERM = re.compile(
    r"\$([0-9][0-9,]*(?:\.[0-9]+)?)(?:\s+per\s+qualifying\s+unit)?\s+for\s+(ad_\d+)",
    re.I,
)


def _unit_terms(question: str) -> dict[str, Decimal] | None:
    sentence = _UNIT_SENTENCE.search(question)
    if sentence is None:
        return None
    terms: dict[str, Decimal] = {}
    for match in _UNIT_TERM.finditer(sentence.group(0)):
        terms.setdefault(match.group(2), Decimal(match.group(1).replace(",", "")))
    return terms or None


def _family(bundle, question: str) -> str:
    request = bundle.request
    if request.objective == "cost_per_outcome":
        return "cost"
    if request.objective == "max_confirmed_outcomes":
        if re.search(r"booking options?|buy each option", question, re.I):
            return "max_option"
        if re.search(
            r"round(?:ing)?\s+(?:the\s+projected\s+count\s+)?down", question, re.I
        ):
            return "max_projection"
        return "max"
    if request.objective == "net_value":
        if request.outcome_value_usd is not None:
            return "net"
        if request.incentive_cost_usd is not None:
            return "net_projection"
        if _unit_terms(question) is not None:
            return "net_unit"
        return "net_unclassified"
    return "unknown"


def _visible_limits(bundle, key: tuple[str, str]) -> tuple[AdLimit, ...]:
    request = bundle.request
    return tuple(
        row
        for row in bundle.ad_limits
        if row.scope_id == key[1]
        and row.ad_id == key[0]
        and row.effective_on <= request.as_of
        and row.reported_on <= request.as_of
    )


def _effective_ad_cap(bundle, key: tuple[str, str]) -> Decimal | None:
    visible = _visible_limits(bundle, key)
    if not visible:
        return None
    latest = max(
        visible, key=lambda row: (row.effective_on, row.reported_on, row.limit_id)
    )
    return latest.max_spend_usd


def _signed_reservation(bundle, key: tuple[str, str]) -> AdLimit | None:
    visible = _visible_limits(bundle, key)
    if not visible:
        return None
    latest = max(
        visible, key=lambda row: (row.effective_on, row.reported_on, row.limit_id)
    )
    signed = [
        row
        for row in visible
        if re.search(
            r"Signed indivisible booking|Signed account finance terms",
            row.reason or "",
            re.I,
        )
    ]
    clean = [
        row
        for row in signed
        if not re.search(
            r"supersedes|superseded by|Not approved for the current booking|Next-cycle",
            row.reason or "",
            re.I,
        )
    ]
    if len(clean) == 1 and clean[0].limit_id == latest.limit_id:
        return clean[0]
    return None


def _contribution(limit: AdLimit) -> Decimal | None:
    match = re.search(
        r"Contribution is \$([0-9][0-9,]*(?:\.[0-9]+)?) per qualifying order",
        limit.reason or "",
        re.I,
    )
    return Decimal(match.group(1).replace(",", "")) if match else None


def _expected_primary(bundle, key: tuple[str, str], evidence: PairEvidence):
    """Return ``(name, value, unit, status)`` recomputed from records."""
    request = bundle.request
    family = _family(bundle, request.question)

    if family == "cost":
        if evidence.outcome_pending:
            return ("cost_per_outcome", None, "USD", PENDING)
        if evidence.outcome_missing or evidence.settled_subtotal == 0:
            return ("cost_per_outcome", None, "USD", UNAVAILABLE)
        return (
            "cost_per_outcome",
            _q2(evidence.spend_usd / Decimal(evidence.settled_subtotal)),
            "USD",
            CONFIRMED,
        )

    if family in ("max", "max_option"):
        if evidence.outcome_pending:
            return ("max_confirmed_outcomes", None, "count", PENDING)
        if evidence.outcome_missing:
            return ("max_confirmed_outcomes", None, "count", UNAVAILABLE)
        return (
            "max_confirmed_outcomes",
            Decimal(evidence.settled_subtotal),
            "count",
            CONFIRMED,
        )

    if family == "max_projection":
        if evidence.outcome_pending:
            return ("max_confirmed_outcomes", None, "count", PENDING)
        if evidence.outcome_missing:
            return ("max_confirmed_outcomes", None, "count", UNAVAILABLE)
        reservation = _signed_reservation(bundle, key)
        if reservation is None or reservation.max_spend_usd is None or evidence.spend_usd == 0:
            return ("max_confirmed_outcomes", None, "count", UNAVAILABLE)
        projected = (
            reservation.max_spend_usd
            * Decimal(evidence.settled_subtotal)
            / evidence.spend_usd
        ).to_integral_value(rounding=ROUND_FLOOR)
        return ("max_confirmed_outcomes", Decimal(projected), "count", PROJECTED)

    if family == "net":
        if evidence.outcome_pending:
            return ("net_value", None, "USD", PENDING)
        if evidence.outcome_missing:
            return ("net_value", None, "USD", UNAVAILABLE)
        value = (
            Decimal(evidence.settled_subtotal) * request.outcome_value_usd
            - evidence.spend_usd
        )
        return ("net_value", _q2(value), "USD", CONFIRMED)

    if family == "net_unit":
        terms = _unit_terms(request.question)
        if terms is None or key[0] not in terms:
            return ("net_value", None, "USD", UNAVAILABLE)
        if evidence.outcome_pending:
            return ("net_value", None, "USD", PENDING)
        if evidence.outcome_missing:
            return ("net_value", None, "USD", UNAVAILABLE)
        return (
            "net_value",
            _q2(terms[key[0]] * Decimal(evidence.settled_subtotal)),
            "USD",
            CONFIRMED,
        )

    if family == "net_projection":
        if evidence.outcome_pending:
            return ("net_value", None, "USD", PENDING)
        if evidence.outcome_missing:
            return ("net_value", None, "USD", UNAVAILABLE)
        reservation = _signed_reservation(bundle, key)
        if (
            reservation is None
            or reservation.max_spend_usd is None
            or request.incentive_cost_usd is None
            or evidence.spend_usd == 0
        ):
            return ("net_value", None, "USD", UNAVAILABLE)
        contribution = _contribution(reservation)
        if contribution is None:
            return ("net_value", None, "USD", UNAVAILABLE)
        projected = (
            reservation.max_spend_usd
            * Decimal(evidence.settled_subtotal)
            / evidence.spend_usd
        ).to_integral_value(rounding=ROUND_FLOOR)
        value = (
            Decimal(projected) * (contribution - request.incentive_cost_usd)
            - reservation.max_spend_usd
        )
        return ("net_value", _q2(value), "USD", PROJECTED)

    return (request.objective, None, "USD", UNAVAILABLE)


def _expected_secondary(bundle, evidence: PairEvidence):
    """Return ``(name, value, unit, status, meets)`` at full precision."""
    request = bundle.request
    if evidence.sec_missing:
        return (request.secondary_metric, None, "percent", UNAVAILABLE, None)
    if evidence.sec_pending:
        return (request.secondary_metric, None, "percent", PENDING, None)
    if evidence.sec_denominator == 0:
        return (request.secondary_metric, None, "percent", UNAVAILABLE, None)
    raw = Decimal(evidence.sec_numerator) * 100 / Decimal(evidence.sec_denominator)
    meets = (
        raw <= request.secondary_limit_pct
        if request.secondary_operator == "<="
        else raw >= request.secondary_limit_pct
    )
    return (request.secondary_metric, _q2(raw), "percent", CONFIRMED, meets)


def _citable_ids(bundle) -> frozenset[str]:
    request = bundle.request
    client_delivery_ids = {delivery.delivery_id for delivery in bundle.client_deliveries}
    scope_ids = {scope.scope_id for scope in bundle.scopes}
    ids = {request.case_id} | scope_ids | {ad.ad_id for ad in bundle.ads}
    ids |= client_delivery_ids
    ids |= {
        report.report_id
        for report in bundle.outcome_reports
        if report.delivery_id in client_delivery_ids
        and report.reported_on <= request.as_of
    }
    ids |= {
        report.report_id
        for report in bundle.secondary_reports
        if report.delivery_id in client_delivery_ids
        and report.reported_on <= request.as_of
    }
    ids |= {
        limit.limit_id
        for limit in bundle.ad_limits
        if limit.scope_id in scope_ids
        and limit.effective_on <= request.as_of
        and limit.reported_on <= request.as_of
    }
    ids |= {
        segment.segment_report_id
        for segment in bundle.video_segments
        if segment.delivery_id in client_delivery_ids
        and segment.reported_on <= request.as_of
    }
    ids |= {
        group.comparison_id
        for group in bundle.comparisons
        if all(
            row.reported_on <= request.as_of
            for arm in group.arms
            for row in arm.rows
        )
    }
    return frozenset(ids)


# ---------------------------------------------------------------------------
# Per-case evaluation
# ---------------------------------------------------------------------------


def _shape_checks(
    allocations: list,
    metrics: list,
    creative: list,
    comparisons: list,
    evidence: list,
) -> list[Check]:
    checks: list[Check] = []

    bad = []
    for entry in allocations:
        if not isinstance(entry, dict) or not {"ad_variant_id", "scope", "allocation_usd"} <= set(entry):
            bad.append(entry)
        elif not isinstance(entry.get("scope"), dict) or "scope_id" not in entry["scope"]:
            bad.append(entry)
    checks.append(
        Check("allocation_shape", FAIL if bad else PASS, f"{len(bad)} malformed allocation entries", OFFICIAL)
    )

    bad = []
    for entry in metrics:
        if not isinstance(entry, dict) or not {"ad_variant_id", "scope", "primary", "secondary"} <= set(entry):
            bad.append(entry)
            continue
        if not {"name", "value", "unit", "status"} <= set(entry.get("primary") or {}):
            bad.append(entry)
        if not {"name", "value", "unit", "status", "operator", "limit", "meets_limit"} <= set(entry.get("secondary") or {}):
            bad.append(entry)
    checks.append(
        Check("metric_shape", FAIL if bad else PASS, f"{len(bad)} malformed metric entries", OFFICIAL)
    )

    bad = [
        entry
        for entry in creative
        if not isinstance(entry, dict)
        or not {"ad_variant_id", "element", "proposed_change"} <= set(entry)
    ]
    checks.append(
        Check("creative_shape", FAIL if bad else PASS, f"{len(bad)} malformed creative entries", OFFICIAL)
    )

    bad = []
    for entry in comparisons:
        if not isinstance(entry, dict) or not {"status", "arms", "varied", "held_fixed"} <= set(entry):
            bad.append(entry)
        elif entry.get("status") == "analyzed" and not {"comparison_id", "finding"} <= set(entry):
            bad.append(entry)
        elif entry.get("status") == "proposed" and "decision_rule" not in entry:
            bad.append(entry)
    checks.append(
        Check("comparison_shape", FAIL if bad else PASS, f"{len(bad)} malformed comparison entries", OFFICIAL)
    )

    bad = [
        entry
        for entry in evidence
        if not isinstance(entry, dict) or not {"source_id", "detail"} <= set(entry)
    ]
    checks.append(
        Check("evidence_shape", FAIL if bad else PASS, f"{len(bad)} malformed evidence entries", OFFICIAL)
    )
    return checks


def evaluate_row(store: DatasetStore, row: dict[str, str]) -> Verdict:
    """Evaluate one output row against its request and the raw records."""
    checks: list[Check] = []
    case_id = str(row.get("case_id", ""))

    try:
        bundle = store.bundle(case_id)
    except Exception as error:  # noqa: BLE001 - any failure is a coverage failure
        return Verdict(
            case_id=case_id,
            status=FAIL,
            reason=f"case_id not found in the scored requests: {error}",
            checks=(Check("case_coverage", FAIL, f"unknown case_id {case_id!r}", OFFICIAL),),
        )

    if tuple(row) != HEADER:
        checks.append(
            Check("output_header", FAIL, f"columns {tuple(row)} != contract {HEADER}", OFFICIAL)
        )
    else:
        checks.append(Check("output_header", PASS, "eight contract columns", OFFICIAL))

    parsed: dict[str, list] = {}
    for column in JSON_COLUMNS:
        try:
            value = json.loads(row[column])
        except (json.JSONDecodeError, TypeError, KeyError) as error:
            checks.append(Check(column, FAIL, f"invalid JSON: {error}", OFFICIAL))
            continue
        if not isinstance(value, list):
            checks.append(Check(column, FAIL, "not a JSON array", OFFICIAL))
            continue
        checks.append(Check(column, PASS, f"{len(value)} entries", OFFICIAL))
        parsed[column] = value

    if len(parsed) != len(JSON_COLUMNS):
        return Verdict(case_id, FAIL, "a JSON cell is not a valid array", tuple(checks))

    allocations = parsed["allocations_json"]
    metrics = parsed["decision_metrics_json"]
    creative = parsed["creative_recommendations_json"]
    comparisons = parsed["comparisons_json"]
    evidence = parsed["evidence_refs_json"]
    checks.extend(_shape_checks(allocations, metrics, creative, comparisons, evidence))

    request = bundle.request
    budget = request.budget_usd
    unallocated = _dec(row["unallocated_budget_usd"])
    total = sum(
        (_dec(entry.get("allocation_usd")) or Decimal("0") for entry in allocations),
        Decimal("0"),
    )
    if unallocated is None:
        checks.append(Check("budget_conservation", FAIL, "unallocated_budget_usd is not numeric", OFFICIAL))
    elif total + unallocated != budget:
        checks.append(
            Check("budget_conservation", FAIL, f"{total} allocated + {unallocated} unallocated != {budget}", OFFICIAL)
        )
    else:
        checks.append(
            Check("budget_conservation", PASS, f"{total} + {unallocated} = {budget}", OFFICIAL)
        )

    candidates = _candidate_pairs(bundle)
    metric_keys = [_pair_key(entry) for entry in metrics]
    if len(metric_keys) != len(set(metric_keys)):
        checks.append(Check("metric_coverage", FAIL, "duplicate pairs in decision_metrics_json", ADDITIONAL))
    elif set(metric_keys) != set(candidates):
        missing = sorted(set(candidates) - set(metric_keys))
        extra = sorted(set(metric_keys) - set(candidates))
        checks.append(
            Check("metric_coverage", FAIL, f"missing={missing[:5]} extra={extra[:5]}", ADDITIONAL)
        )
    else:
        checks.append(
            Check("metric_coverage", PASS, f"{len(candidates)} candidate pairs reported once", ADDITIONAL)
        )

    options_plan = bool(
        re.search(r"booking options?|buy each option", request.question, re.I)
    )
    expected_secondary_by_key: dict[tuple[str, str], tuple] = {}

    for entry in metrics:
        key = _pair_key(entry)
        if key not in candidates:
            checks.append(Check("pair_ownership", FAIL, f"{_label(key)} is not an eligible client candidate", OFFICIAL))
            continue
        evidence_pair = _recompute_pair(bundle, candidates[key])
        expected_primary = _expected_primary(bundle, key, evidence_pair)
        expected_secondary = _expected_secondary(bundle, evidence_pair)
        expected_secondary_by_key[key] = expected_secondary

        primary = entry.get("primary") or {}
        actual_primary = (
            primary.get("name"),
            _dec(primary.get("value")),
            primary.get("unit"),
            primary.get("status"),
        )
        if actual_primary != expected_primary:
            checks.append(
                Check(
                    "primary_recompute",
                    FAIL,
                    f"{_label(key)}: reported {actual_primary} != recomputed {expected_primary}",
                    ADDITIONAL,
                )
            )

        secondary = entry.get("secondary") or {}
        actual_secondary = (
            secondary.get("name"),
            _dec(secondary.get("value")),
            secondary.get("unit"),
            secondary.get("status"),
            secondary.get("meets_limit"),
        )
        expected_secondary_cmp = (
            expected_secondary[0],
            expected_secondary[1],
            expected_secondary[2],
            expected_secondary[3],
            expected_secondary[4],
        )
        if actual_secondary != expected_secondary_cmp:
            checks.append(
                Check(
                    "secondary_recompute",
                    FAIL,
                    f"{_label(key)}: reported {actual_secondary} != recomputed {expected_secondary_cmp}",
                    ADDITIONAL,
                )
            )

        if primary.get("status") == PENDING and primary.get("value") is not None:
            checks.append(Check("status_honesty", FAIL, f"{_label(key)} pending with a value", OFFICIAL))
        if primary.get("status") == CONFIRMED and primary.get("value") is None:
            checks.append(Check("status_honesty", FAIL, f"{_label(key)} confirmed without a value", OFFICIAL))
        if secondary.get("status") == PENDING and (
            secondary.get("value") is not None or secondary.get("meets_limit") is not None
        ):
            checks.append(
                Check("status_honesty", FAIL, f"{_label(key)} pending guardrail has a value or a limit check", OFFICIAL)
            )

    ad_caps: dict[tuple[str, str], Decimal | None] = {
        key: _effective_ad_cap(bundle, key) for key in candidates
    }
    scope_totals: dict[str, Decimal] = defaultdict(Decimal)
    allocated: set[tuple[str, str]] = set()
    for entry in allocations:
        key = _pair_key(entry)
        amount = _dec(entry.get("allocation_usd"))
        if key in allocated:
            checks.append(Check("allocation_ownership", FAIL, f"duplicate allocation {_label(key)}", OFFICIAL))
            continue
        allocated.add(key)
        if amount is None or amount <= 0:
            checks.append(Check("allocation_ownership", FAIL, f"{_label(key)} has a non-positive amount", OFFICIAL))
            continue
        if key not in candidates:
            checks.append(Check("allocation_ownership", FAIL, f"{_label(key)} is not an eligible client candidate", OFFICIAL))
            continue
        if key not in metric_keys:
            checks.append(Check("allocation_ownership", FAIL, f"{_label(key)} has no decision metric", ADDITIONAL))
        cap = ad_caps[key]
        if cap is not None and amount > cap:
            checks.append(
                Check("ad_cap", FAIL, f"{_label(key)} allocated {amount} above ad cap {cap}", ADDITIONAL)
            )
        scope_totals[key[1]] += amount

        expected_secondary = expected_secondary_by_key.get(key)
        if expected_secondary is not None and expected_secondary[4] is not True:
            status = WARN if options_plan else FAIL
            checks.append(
                Check(
                    "guardrail_gate",
                    status,
                    f"{_label(key)} is funded but its guardrail is "
                    f"{expected_secondary[3]} ({expected_secondary[1]}%)",
                    ADDITIONAL,
                )
            )

    for scope_id, amount in scope_totals.items():
        scope_cap = next(
            (scope.max_spend_usd for scope in bundle.scopes if scope.scope_id == scope_id),
            None,
        )
        if scope_cap is not None and amount > scope_cap:
            checks.append(
                Check(
                    "scope_cap",
                    FAIL,
                    f"{scope_id} allocated {amount} above shared scope cap {scope_cap}",
                    ADDITIONAL,
                )
            )

    citable = _citable_ids(bundle)
    uncitable = [
        entry.get("source_id")
        for entry in evidence
        if entry.get("source_id") not in citable
    ]
    if uncitable:
        checks.append(
            Check("evidence_ownership", FAIL, f"uncitable source IDs: {sorted(set(uncitable))[:5]}", OFFICIAL)
        )
    else:
        checks.append(Check("evidence_ownership", PASS, f"{len(evidence)} citations resolve at cutoff", OFFICIAL))

    client_ads = {ad.ad_id for ad in bundle.client_ads}
    segments = {segment.segment_report_id: segment for segment in bundle.video_segments}
    for entry in creative:
        ad_id = entry.get("ad_variant_id")
        if ad_id is not None and ad_id not in client_ads:
            checks.append(Check("creative_grounding", FAIL, f"creative names non-client ad {ad_id}", OFFICIAL))
        source_id = entry.get("source_id")
        if source_id is not None and source_id not in citable:
            checks.append(Check("creative_grounding", FAIL, f"creative cites uncitable {source_id}", OFFICIAL))
        segment = segments.get(source_id)
        if segment is not None:
            for minutes, seconds in re.findall(r"(\d{2}):(\d{2}(?:\.\d)?)", entry.get("reference") or ""):
                point = Decimal(minutes) * 60 + Decimal(seconds)
                start = Decimal(segment.segment_start_ms) / 1000
                end = Decimal(segment.segment_end_ms) / 1000
                if not start <= point <= end:
                    checks.append(
                        Check("creative_grounding", FAIL, f"reference {minutes}:{seconds} outside segment {start}-{end}s", OFFICIAL)
                    )

    groups = {group.comparison_id: group for group in bundle.comparisons}
    for entry in comparisons:
        status = entry.get("status")
        if status == "analyzed":
            comparison_id = entry.get("comparison_id")
            if comparison_id not in groups:
                checks.append(Check("comparison_grounding", FAIL, f"analyzed unknown comparison {comparison_id}", OFFICIAL))
                continue
            group = groups[comparison_id]
            arm_ids = {arm.arm_id for arm in group.arms}
            if not set(entry.get("arms") or []) <= arm_ids:
                checks.append(Check("comparison_grounding", FAIL, f"arms not in {comparison_id}", OFFICIAL))
            if any(row.reported_on > request.as_of for arm in group.arms for row in arm.rows):
                checks.append(Check("comparison_grounding", FAIL, f"{comparison_id} is not visible at cutoff", OFFICIAL))
            if not entry.get("finding"):
                checks.append(Check("comparison_grounding", FAIL, f"{comparison_id} has no finding", OFFICIAL))
        elif status == "proposed":
            if entry.get("comparison_id") is not None:
                checks.append(Check("comparison_grounding", FAIL, "proposed comparison has an ID", OFFICIAL))
            if len(entry.get("arms") or []) < 2:
                checks.append(Check("comparison_grounding", FAIL, "proposed comparison has fewer than two arms", OFFICIAL))
            if not entry.get("decision_rule"):
                checks.append(Check("comparison_grounding", FAIL, "proposed comparison has no decision rule", OFFICIAL))
        else:
            checks.append(Check("comparison_grounding", FAIL, f"unknown comparison status {status}", OFFICIAL))

    rationale = row.get("rationale") or ""
    if not rationale.strip():
        checks.append(Check("rationale", FAIL, "rationale is empty", OFFICIAL))
    else:
        missing_ads = [
            entry.get("ad_variant_id")
            for entry in allocations
            if entry.get("ad_variant_id") not in rationale
        ]
        if missing_ads:
            checks.append(
                Check("rationale", FAIL, f"rationale omits funded ads {sorted(set(missing_ads))[:5]}", ADDITIONAL)
            )
        if unallocated is not None and unallocated > 0:
            variants = {
                format(unallocated.normalize(), "f"),
                format(unallocated, "f"),
                f"{unallocated:.2f}",
                str(int(unallocated)) if unallocated == unallocated.to_integral_value() else "",
            }
            if not any(variant and variant in rationale for variant in variants):
                checks.append(
                    Check("rationale", FAIL, f"rationale omits unallocated amount {unallocated}", ADDITIONAL)
                )
        if not allocations and "hold" not in rationale.lower() and "unallocated" not in rationale.lower():
            checks.append(Check("rationale", WARN, "zero-allocation rationale does not say hold or unallocated", ADDITIONAL))

    failures = [check for check in checks if check.status == FAIL]
    return Verdict(
        case_id=case_id,
        status=FAIL if failures else PASS,
        reason=failures[0].detail if failures else "all checks passed",
        checks=tuple(checks),
    )


# ---------------------------------------------------------------------------
# File-level evaluation
# ---------------------------------------------------------------------------


def evaluate(store: DatasetStore, rows: list[dict[str, str]]) -> EvaluationRun:
    """Evaluate a whole output file against the scored request set."""
    expected = list(store.case_ids())
    by_case: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        by_case[row.get("case_id", "")].append(row)

    coverage: list[Check] = []
    missing = [case_id for case_id in expected if case_id not in by_case]
    extra = sorted(set(by_case) - set(expected))
    duplicates = sorted(case_id for case_id, items in by_case.items() if len(items) > 1)
    if missing:
        coverage.append(Check("case_coverage", FAIL, f"missing rows: {missing[:5]} ({len(missing)})", OFFICIAL))
    if extra:
        coverage.append(Check("case_coverage", FAIL, f"unexpected rows: {extra[:5]} ({len(extra)})", OFFICIAL))
    if duplicates:
        coverage.append(Check("case_coverage", FAIL, f"duplicate rows: {duplicates[:5]}", OFFICIAL))
    if not (missing or extra or duplicates):
        coverage.append(Check("case_coverage", PASS, f"{len(expected)} scored cases, one row each", OFFICIAL))

    verdicts = []
    for case_id in expected:
        items = by_case.get(case_id)
        if not items:
            verdicts.append(
                Verdict(case_id, FAIL, "missing output row", (Check("case_coverage", FAIL, "no row for this case", OFFICIAL),))
            )
        else:
            verdicts.append(evaluate_row(store, items[0]))
    return EvaluationRun(verdicts=tuple(verdicts), coverage=tuple(coverage))


def load_output(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="evaluate.py",
        description="Evaluate generated campaign plans independently.",
    )
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--output", default="output.csv")
    args = parser.parse_args(argv)

    data_dir = args.data_dir or os.environ.get("ORCHESTRATE_DATA_DIR")
    if not data_dir:
        parser.error("--data-dir or ORCHESTRATE_DATA_DIR is required")

    store = DatasetStore.load(data_dir)
    rows = load_output(args.output)
    run = evaluate(store, rows)

    for check in run.coverage:
        print(f"{check.status.upper():5} coverage: {check.detail}")
    for verdict in run.verdicts:
        if verdict.status == FAIL:
            print(f"FAIL  {verdict.case_id}: {verdict.reason}")
            for check in verdict.failures:
                print(f"      - {check.step} [{check.origin}]: {check.detail}")
    print(
        f"evaluated {len(run.verdicts)} cases: "
        f"{run.passed} passed, {run.failed} failed"
    )
    return 0 if run.failed == 0 and all(check.status != FAIL for check in run.coverage) else 1


if __name__ == "__main__":
    raise SystemExit(main())
