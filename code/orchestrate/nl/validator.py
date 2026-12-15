"""Validation layer for LLM-produced request interpretations (experimental).

The JSON shape is defined by ``request_schema.json``. This module checks an
interpretation against the records actually present in the dataset. It never
allocates money, never changes a cap or an eligibility flag, and never turns an
interpretation into a decision: the completed stages (3, 4A, 4B, 4C) remain
authoritative.

Rules implemented from the schema and the dataset
-------------------------------------------------
* Only the schema's fields are accepted; an unknown field is an error.
* ``budget_usd`` is a plain decimal string parsed with ``Decimal``. Floats,
  ``NaN``, ``Infinity`` and exponent notation are rejected because the schema
  says "Decimal amount represented as a string, never a float".
* Campaign, case, location, objective, success event and guardrail names are
  checked against real records. Nothing is inferred from a string that does not
  resolve.
* A location resolves only by an exact case-insensitive match on a scope's
  ``region`` or ``country``; there is no fuzzy matching.
* Missing context or ambiguity produces a clarification request, never a guess.
* Explicit values are never silently replaced by the reference case's values.
  A difference is recorded as an explicit warning.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from orchestrate.data.models import CaseScope, MarketingRequest
from orchestrate.data.store import DatasetStore

ERROR = "error"
CLARIFICATION = "clarification"
WARNING = "warning"

_REQUIRED_FIELDS = (
    "campaign_id",
    "reference_case_id",
    "budget_usd",
    "include_locations",
    "exclude_locations",
    "objective",
    "success_event",
    "secondary_constraint",
    "creative_requested",
    "comparison_requested",
    "clarification_required",
    "clarification_question",
    "assumptions",
    "source_quotes",
)
_SECONDARY_FIELDS = {"metric", "operator", "limit"}
_OPERATORS = {"<", "<=", "=", ">=", ">"}
_PLAIN_DECIMAL = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """One problem found in an interpretation."""

    code: str
    message: str
    field: str | None
    severity: str  # "error" | "clarification" | "warning"


@dataclass(frozen=True, slots=True)
class NormalizedRequest:
    """The interpretation after every reference was resolved.

    This is not an allocation: it carries no amount, cap or ranking.
    """

    campaign_id: str | None
    reference_case_id: str | None
    budget_usd: Decimal | None
    include_scope_ids: tuple[str, ...]
    exclude_scope_ids: tuple[str, ...]
    objective: str | None
    success_event: str | None
    secondary_constraint: tuple[str, str, Decimal] | None
    creative_requested: bool
    comparison_requested: bool


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Outcome of validating one interpretation."""

    ok: bool
    issues: tuple[ValidationIssue, ...]
    clarification_question: str | None
    normalized: NormalizedRequest | None

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == ERROR)

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == WARNING)


def _all_requests(store: DatasetStore) -> tuple[MarketingRequest, ...]:
    samples = store.sample_requests.all() if store.sample_requests else ()
    return (*store.requests.all(), *samples)


def _find_case(store: DatasetStore, case_id: str) -> MarketingRequest | None:
    found = store.requests.find(case_id)
    if found is None and store.sample_requests is not None:
        found = store.sample_requests.find(case_id)
    return found


def _campaign_case_ids(store: DatasetStore, campaign_id: str) -> tuple[str, ...]:
    ids = [request.case_id for request in store.requests.for_campaign(campaign_id)]
    if store.sample_requests is not None:
        ids.extend(
            request.case_id
            for request in store.sample_requests.for_campaign(campaign_id)
        )
    return tuple(ids)


def _campaign_scopes(store: DatasetStore, campaign_id: str) -> tuple[CaseScope, ...]:
    return tuple(
        scope
        for case_id in _campaign_case_ids(store, campaign_id)
        for scope in store.scopes.for_case(case_id)
    )


def _match_scopes(
    scopes: tuple[CaseScope, ...], location: str
) -> tuple[CaseScope, ...]:
    needle = location.strip().casefold()
    return tuple(
        scope
        for scope in scopes
        if (scope.region and scope.region.strip().casefold() == needle)
        or (scope.country and scope.country.strip().casefold() == needle)
    )


def _parse_budget(value) -> tuple[Decimal | None, str | None]:
    """Parse the schema's decimal-string budget. Returns (amount, error)."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, "budget_usd must be a string or null, never a JSON number"
    text = value.strip()
    if not _PLAIN_DECIMAL.match(text):
        return None, f"budget_usd {value!r} is not a plain decimal amount"
    try:
        amount = Decimal(text)
    except InvalidOperation:  # pragma: no cover - regex guards this
        return None, f"budget_usd {value!r} is not a decimal amount"
    if not amount.is_finite() or amount < 0:
        return None, f"budget_usd {value!r} must be finite and non-negative"
    return amount, None


def _is_str_or_none(value) -> bool:
    return value is None or isinstance(value, str)


def _is_string_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def validate_interpretation(
    payload: Mapping,
    *,
    store: DatasetStore,
    source_text: str | None = None,
) -> ValidationResult:
    """Validate one LLM interpretation against the dataset.

    ``source_text`` is the original user request. When it is supplied, every
    ``source_quotes`` entry must be an exact substring of it.
    """
    issues: list[ValidationIssue] = []

    def add(
        code: str,
        message: str,
        field: str | None = None,
        severity: str = ERROR,
    ) -> None:
        issues.append(ValidationIssue(code, message, field, severity))

    if not isinstance(payload, Mapping):
        return ValidationResult(
            ok=False,
            issues=(
                ValidationIssue(
                    "invalid_payload",
                    "the interpretation must be a JSON object",
                    None,
                    ERROR,
                ),
            ),
            clarification_question=None,
            normalized=None,
        )

    for field in sorted(set(payload) - set(_REQUIRED_FIELDS)):
        add("unknown_field", f"field {field!r} is not in the schema", field)
    for field in _REQUIRED_FIELDS:
        if field not in payload:
            add("missing_field", f"required field {field!r} is missing", field)

    # --- type checks -----------------------------------------------------
    campaign = payload.get("campaign_id")
    case_id = payload.get("reference_case_id")
    budget_value = payload.get("budget_usd")
    include = payload.get("include_locations")
    exclude = payload.get("exclude_locations")
    objective = payload.get("objective")
    event = payload.get("success_event")
    secondary = payload.get("secondary_constraint")
    creative = payload.get("creative_requested")
    comparison = payload.get("comparison_requested")
    needs_clarification = payload.get("clarification_required")
    clarification = payload.get("clarification_question")
    assumptions = payload.get("assumptions")
    quotes = payload.get("source_quotes")

    for field, value in (("campaign_id", campaign), ("reference_case_id", case_id),
                         ("objective", objective), ("success_event", event),
                         ("clarification_question", clarification)):
        if field in payload and not _is_str_or_none(value):
            add("invalid_type", f"{field} must be a string or null", field)
    if "budget_usd" in payload and not _is_str_or_none(budget_value):
        add("invalid_type", "budget_usd must be a string or null", "budget_usd")
    for field, value in (("include_locations", include), ("exclude_locations", exclude),
                         ("assumptions", assumptions), ("source_quotes", quotes)):
        if field in payload and not _is_string_list(value):
            add("invalid_type", f"{field} must be an array of strings", field)
    for field, value in (("creative_requested", creative),
                         ("comparison_requested", comparison),
                         ("clarification_required", needs_clarification)):
        if field in payload and not isinstance(value, bool):
            add("invalid_type", f"{field} must be a boolean", field)

    secondary_valid = False
    if secondary is None:
        secondary_valid = "secondary_constraint" in payload
    elif not isinstance(secondary, Mapping):
        add("invalid_type", "secondary_constraint must be an object or null", "secondary_constraint")
    else:
        extra = sorted(set(secondary) - _SECONDARY_FIELDS)
        for field in extra:
            add("unknown_field", f"secondary_constraint.{field} is not in the schema", "secondary_constraint")
        for field in _SECONDARY_FIELDS:
            if field not in secondary:
                add("missing_field", f"secondary_constraint.{field} is missing", "secondary_constraint")
        metric_ok = isinstance(secondary.get("metric"), str)
        operator_ok = (
            isinstance(secondary.get("operator"), str)
            and secondary.get("operator") in _OPERATORS
        )
        limit = secondary.get("limit")
        limit_ok = (
            isinstance(limit, (int, float, Decimal))
            and not isinstance(limit, bool)
        )
        if "metric" in secondary and not metric_ok:
            add("invalid_type", "secondary_constraint.metric must be a string", "secondary_constraint")
        if "operator" in secondary and not operator_ok:
            add("invalid_type", f"secondary_constraint.operator must be one of {sorted(_OPERATORS)}", "secondary_constraint")
        if "limit" in secondary and not limit_ok:
            add("invalid_type", "secondary_constraint.limit must be a number", "secondary_constraint")
        secondary_valid = metric_ok and operator_ok and limit_ok and not extra

    # Safe locals for the checks below: malformed values are reported once
    # and never iterated or hashed.
    campaign_ref = campaign if isinstance(campaign, str) else None
    case_ref = case_id if isinstance(case_id, str) else None
    include_list = include if _is_string_list(include) else []
    exclude_list = exclude if _is_string_list(exclude) else []
    assumptions_list = assumptions if _is_string_list(assumptions) else []
    quotes_list = quotes if _is_string_list(quotes) else []

    # --- budget ----------------------------------------------------------
    budget, budget_error = _parse_budget(budget_value)
    if budget_error:
        add("invalid_budget", budget_error, "budget_usd")

    # --- campaign and reference case ------------------------------------
    known_campaign = None
    if campaign_ref is not None:
        if campaign_ref in store.briefs:
            known_campaign = campaign_ref
        else:
            add("unknown_campaign", f"campaign {campaign_ref!r} is not in the dataset", "campaign_id")

    reference: MarketingRequest | None = None
    if case_ref is not None:
        reference = _find_case(store, case_ref)
        if reference is None:
            add("unknown_case", f"case {case_ref!r} is not in the dataset", "reference_case_id")
        elif known_campaign is not None and reference.campaign_id != known_campaign:
            add(
                "campaign_case_mismatch",
                f"case {case_ref!r} belongs to {reference.campaign_id!r}, not {known_campaign!r}",
                "reference_case_id",
            )

    if campaign is None and case_id is None:
        add(
            "missing_context",
            "Which campaign or reference case should this request use?",
            None,
            CLARIFICATION,
        )
    elif campaign_ref is not None and case_ref is None and known_campaign is not None:
        count = len(_campaign_case_ids(store, known_campaign))
        if count > 1:
            add(
                "ambiguous_case",
                f"{known_campaign} has {count} cases; which case should be used?",
                "reference_case_id",
                CLARIFICATION,
            )

    # --- locations -------------------------------------------------------
    available: tuple[CaseScope, ...] = ()
    if reference is not None:
        available = store.scopes.for_case(reference.case_id)
    elif known_campaign is not None:
        available = _campaign_scopes(store, known_campaign)

    include_ids: list[str] = []
    exclude_ids: list[str] = []
    if available:
        seen: dict[str, str] = {}
        for location in include_list:
            matches = _match_scopes(available, location)
            if not matches:
                add("unknown_location", f"location {location!r} matches no scope of this case", "include_locations")
                continue
            key = location.strip().casefold()
            if key in seen:
                add("duplicate_location", f"location {location!r} is listed more than once", "include_locations", WARNING)
            seen[key] = location
            include_ids.extend(scope.scope_id for scope in matches)
            if all(scope.eligible is not True for scope in matches):
                add("location_not_eligible", f"location {location!r} has no eligible scope", "include_locations")
        for location in exclude_list:
            matches = _match_scopes(available, location)
            if not matches:
                add("unknown_location", f"location {location!r} matches no scope of this case", "exclude_locations")
                continue
            exclude_ids.extend(scope.scope_id for scope in matches)
        include_set = {location.strip().casefold() for location in include_list}
        exclude_set = {location.strip().casefold() for location in exclude_list}
        for location in sorted(include_set & exclude_set):
            add(
                "contradictory_location",
                f"location {location!r} is both included and excluded",
                "include_locations",
            )

    # --- objective -------------------------------------------------------
    known_objectives = {request.objective for request in _all_requests(store)}
    if isinstance(objective, str):
        if objective not in known_objectives:
            add("unsupported_objective", f"objective {objective!r} is not supported; known: {sorted(known_objectives)}", "objective")
        elif reference is not None and objective != reference.objective:
            add(
                "objective_not_supported",
                f"case {reference.case_id} is defined for {reference.objective!r}, not {objective!r}",
                "objective",
            )

    # --- success event ---------------------------------------------------
    known_events = {request.success_event for request in _all_requests(store)}
    if isinstance(event, str):
        if reference is not None:
            if event != reference.success_event:
                add(
                    "success_event_not_supported",
                    f"case {reference.case_id} counts {reference.success_event!r}, not {event!r}",
                    "success_event",
                )
        elif event not in known_events:
            add("unknown_success_event", f"event {event!r} is not in the dataset", "success_event")

    # --- secondary constraint -------------------------------------------
    if secondary_valid and isinstance(secondary, Mapping):
        metric = secondary["metric"]
        operator = secondary["operator"]
        limit = Decimal(str(secondary["limit"]))
        if not limit.is_finite() or limit < 0:
            add("invalid_secondary_limit", "the limit must be finite and non-negative", "secondary_constraint")
        known_metrics = {request.secondary_metric for request in _all_requests(store)}
        if metric not in known_metrics:
            add("unknown_secondary_metric", f"guardrail metric {metric!r} is not in the dataset", "secondary_constraint")
        elif reference is not None:
            if metric != reference.secondary_metric:
                add(
                    "secondary_metric_not_supported",
                    f"case {reference.case_id} protects {reference.secondary_metric!r}, not {metric!r}",
                    "secondary_constraint",
                )
            elif operator != reference.secondary_operator:
                add(
                    "secondary_operator_conflict",
                    f"case {reference.case_id} uses {reference.secondary_operator!r} for this metric",
                    "secondary_constraint",
                )
            elif limit != Decimal(reference.secondary_limit_pct):
                add(
                    "secondary_limit_override",
                    f"limit {limit} differs from the case's {reference.secondary_limit_pct}; the explicit value is kept",
                    "secondary_constraint",
                    WARNING,
                )

    # --- clarification flags --------------------------------------------
    if needs_clarification is True:
        if not isinstance(clarification, str) or not clarification.strip():
            add(
                "invalid_clarification",
                "clarification_required is true but clarification_question is empty",
                "clarification_question",
            )
        else:
            add("clarification_requested", clarification.strip(), "clarification_question", CLARIFICATION)
    elif needs_clarification is False and clarification is not None:
        add(
            "unexpected_clarification_question",
            "clarification_question is set while clarification_required is false",
            "clarification_question",
        )

    # --- assumptions and quotes -----------------------------------------
    for assumption in assumptions_list:
        if not assumption.strip():
            add("invalid_assumption", "assumptions must not contain empty strings", "assumptions")

    if isinstance(quotes, list):
        if not quotes_list:
            add("ungrounded_interpretation", "no source quotes support the interpretation", "source_quotes", WARNING)
        if source_text is not None:
            for quote in quotes_list:
                if not quote:
                    add("quote_not_verbatim", "source quotes must not be empty", "source_quotes")
                elif quote not in source_text:
                    add("quote_not_verbatim", f"quote {quote!r} is not an exact excerpt of the request", "source_quotes")
        else:
            add("quotes_unverified", "the original request text was not supplied; quotes could not be checked", "source_quotes", WARNING)

    # --- inherited constraints are recorded, never applied silently ------
    if reference is not None:
        inherited = []
        if objective is None:
            inherited.append(f"objective={reference.objective!r}")
        if event is None:
            inherited.append(f"success_event={reference.success_event!r}")
        if secondary is None:
            inherited.append(
                f"secondary={reference.secondary_metric!r} {reference.secondary_operator} {reference.secondary_limit_pct}"
            )
        if inherited:
            add(
                "inherited_constraint",
                "not stated, so the reference case's values would apply downstream: " + ", ".join(inherited),
                None,
                WARNING,
            )

    errors = [issue for issue in issues if issue.severity == ERROR]
    clarifications = [issue for issue in issues if issue.severity == CLARIFICATION]
    ok = not errors and not clarifications
    normalized = None
    if ok:
        normalized = NormalizedRequest(
            campaign_id=campaign,
            reference_case_id=case_id,
            budget_usd=budget,
            include_scope_ids=tuple(dict.fromkeys(sorted(include_ids))),
            exclude_scope_ids=tuple(dict.fromkeys(sorted(exclude_ids))),
            objective=objective,
            success_event=event,
            secondary_constraint=(
                (secondary["metric"], secondary["operator"], Decimal(str(secondary["limit"])))
                if isinstance(secondary, Mapping)
                else None
            ),
            creative_requested=bool(creative),
            comparison_requested=bool(comparison),
        )
    return ValidationResult(
        ok=ok,
        issues=tuple(issues),
        clarification_question=(
            clarifications[0].message if clarifications else None
        ),
        normalized=normalized,
    )
