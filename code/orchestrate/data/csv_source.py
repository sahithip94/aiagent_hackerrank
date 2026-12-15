"""Load marketing requests from the scored CSV.

The scored file is the only required CSV. The sample requests and the two
output templates are optional and are never opened while loading scored work,
so a machine with only the scored inputs still runs.

Header handling is exact. The 13 columns must be present, in the documented
order, with no extras. A silent rename or reorder would shift every value into
the wrong field, so it fails instead.
"""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from orchestrate.data.errors import DataFormatError, DatasetNotFoundError
from orchestrate.data.models import MarketingRequest
from orchestrate.data.normalize import (
    parse_date,
    parse_integral,
    parse_money,
    required_text,
)

#: The exact request CSV header, in order.
REQUEST_COLUMNS: tuple[str, ...] = (
    "case_id",
    "campaign_id",
    "question",
    "as_of",
    "decision_deadline",
    "budget_usd",
    "objective",
    "success_event",
    "outcome_value_usd",
    "incentive_cost_usd",
    "secondary_metric",
    "secondary_operator",
    "secondary_limit_pct",
)


def _check_header(
    fieldnames: list[str] | None, *, source: str, path: Path
) -> None:
    if fieldnames is None:
        raise DataFormatError(
            source=source,
            value=None,
            reason="file is empty; expected the request header row",
        )
    if tuple(fieldnames) == REQUEST_COLUMNS:
        return

    missing = [name for name in REQUEST_COLUMNS if name not in fieldnames]
    unexpected = [name for name in fieldnames if name not in REQUEST_COLUMNS]
    if missing:
        raise DataFormatError(
            source=source,
            column=missing[0],
            value=fieldnames,
            reason=(
                "required column is missing; expected header "
                f"{list(REQUEST_COLUMNS)} (missing: {missing})"
            ),
        )
    if unexpected:
        raise DataFormatError(
            source=source,
            column=unexpected[0],
            value=fieldnames,
            reason=(
                "unexpected column in the header; the loader would ignore it "
                f"(unexpected: {unexpected})"
            ),
        )
    raise DataFormatError(
        source=source,
        value=fieldnames,
        reason=(
            "header columns are in a different order; expected "
            f"{list(REQUEST_COLUMNS)}"
        ),
    )


def load_requests(path: str | Path) -> tuple[MarketingRequest, ...]:
    """Load one requests CSV into typed, immutable records.

    Raises
    ------
    DatasetNotFoundError
        If the file is absent.
    DataFormatError
        If the header is wrong, a value cannot be parsed, or a ``case_id`` is
        duplicated. The message names the file, line, and column.
    """
    source_path = Path(path)
    if not source_path.is_file():
        raise DatasetNotFoundError(source_path, "requests CSV does not exist")

    source = source_path.name
    records: list[MarketingRequest] = []
    first_seen: dict[str, int] = {}

    with source_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        _check_header(reader.fieldnames, source=source, path=source_path)

        for row in reader:
            line = reader.line_num
            if None in row and row[None]:
                raise DataFormatError(
                    source=source,
                    row=line,
                    value=row[None],
                    reason="row has more values than the header has columns",
                )

            case_id = required_text(
                row.get("case_id"), source=source, column="case_id", row=line
            )
            if case_id in first_seen:
                raise DataFormatError(
                    source=source,
                    column="case_id",
                    row=line,
                    value=case_id,
                    reason=(
                        "duplicate case_id; first seen on line "
                        f"{first_seen[case_id]}"
                    ),
                )
            first_seen[case_id] = line

            records.append(
                MarketingRequest(
                    case_id=case_id,
                    campaign_id=required_text(
                        row.get("campaign_id"),
                        source=source,
                        column="campaign_id",
                        row=line,
                    ),
                    question=required_text(
                        row.get("question"),
                        source=source,
                        column="question",
                        row=line,
                    ),
                    as_of=parse_date(
                        row.get("as_of"),
                        source=source,
                        column="as_of",
                        row=line,
                    ),
                    decision_deadline=parse_date(
                        row.get("decision_deadline"),
                        source=source,
                        column="decision_deadline",
                        row=line,
                    ),
                    budget_usd=parse_money(
                        row.get("budget_usd"),
                        source=source,
                        column="budget_usd",
                        row=line,
                        minimum=Decimal("0"),
                    ),
                    objective=required_text(
                        row.get("objective"),
                        source=source,
                        column="objective",
                        row=line,
                    ),
                    success_event=required_text(
                        row.get("success_event"),
                        source=source,
                        column="success_event",
                        row=line,
                    ),
                    outcome_value_usd=parse_money(
                        row.get("outcome_value_usd"),
                        source=source,
                        column="outcome_value_usd",
                        row=line,
                        nullable=True,
                    ),
                    incentive_cost_usd=parse_money(
                        row.get("incentive_cost_usd"),
                        source=source,
                        column="incentive_cost_usd",
                        row=line,
                        nullable=True,
                    ),
                    secondary_metric=required_text(
                        row.get("secondary_metric"),
                        source=source,
                        column="secondary_metric",
                        row=line,
                    ),
                    secondary_operator=required_text(
                        row.get("secondary_operator"),
                        source=source,
                        column="secondary_operator",
                        row=line,
                    ),
                    secondary_limit_pct=parse_integral(
                        row.get("secondary_limit_pct"),
                        source=source,
                        column="secondary_limit_pct",
                        row=line,
                        minimum=0,
                        maximum=100,
                    ),
                )
            )

    return tuple(records)


def load_sample_requests(
    path: str | Path | None, source_label: str = "sample_marketing_requests.csv"
) -> tuple[MarketingRequest, ...] | None:
    """Load the optional sample requests, or return ``None`` when absent.

    ``None`` means "this dataset does not ship samples", which is a valid
    setup. A path that is provided but unreadable still raises.
    """
    if path is None:
        return None
    return load_requests(path)
