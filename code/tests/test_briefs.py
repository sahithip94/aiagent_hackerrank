"""Tests for the campaign brief parser.

The fixture text copies the real brief structure exactly, including the
top-level ``Campaign ID`` bullet that appears before any ``##`` heading.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from orchestrate.data.briefs import load_briefs, parse_brief
from orchestrate.data.errors import DataFormatError, DatasetNotFoundError

VALID_BRIEF = """# Acme · From click to first order

- **Campaign ID** `campaign_01`

## What the campaign is about

Get new customers to place a first order in the app.

## Success criteria

- **Primary metric** Cost per first fulfilled order.
- **Qualifying outcome** One first paid order within 48 hours.

## Budget

- **Total budget** USD 1,200.
- **Testing allowance** Up to USD 580 of the total.
- **Decision deadline** Within 48 hours of the reporting cutoff.
"""


def write_brief(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------


def test_parse_brief_extracts_required_fields(tmp_path: Path) -> None:
    path = write_brief(tmp_path, "acme.md", VALID_BRIEF)
    brief = parse_brief(path)

    assert brief.campaign_id == "campaign_01"
    assert brief.title == "Acme · From click to first order"
    assert brief.about.startswith("Get new customers")
    assert brief.primary_metric == "Cost per first fulfilled order."
    assert brief.qualifying_outcome == "One first paid order within 48 hours."
    assert brief.total_budget_usd == Decimal("1200")
    assert isinstance(brief.total_budget_usd, Decimal)
    assert brief.testing_allowance_usd == Decimal("580")
    assert brief.decision_deadline_rule == (
        "Within 48 hours of the reporting cutoff."
    )
    assert brief.source_path == "acme.md"


def test_parse_brief_preserves_raw_sections(tmp_path: Path) -> None:
    path = write_brief(tmp_path, "acme.md", VALID_BRIEF)
    brief = parse_brief(path)
    headings = [heading for heading, _ in brief.sections]
    assert "What the campaign is about" in headings
    assert "Success criteria" in headings
    assert "Budget" in headings
    budget_body = dict(brief.sections)["Budget"]
    assert "USD 1,200" in budget_body


def test_parse_brief_accepts_thousands_separator(tmp_path: Path) -> None:
    text = VALID_BRIEF.replace("USD 1,200", "USD 1,200")
    path = write_brief(tmp_path, "acme.md", text)
    assert parse_brief(path).total_budget_usd == Decimal("1200")


# --------------------------------------------------------------------------
# strict failures
# --------------------------------------------------------------------------


def test_missing_required_field_names_the_field(tmp_path: Path) -> None:
    text = VALID_BRIEF.replace("- **Total budget** USD 1,200.\n", "")
    path = write_brief(tmp_path, "acme.md", text)
    with pytest.raises(DataFormatError) as excinfo:
        parse_brief(path)
    assert excinfo.value.column == "Total budget"
    assert "acme.md" in str(excinfo.value)


def test_missing_required_section_names_the_heading(tmp_path: Path) -> None:
    text = VALID_BRIEF.replace("## Success criteria", "## Other")
    path = write_brief(tmp_path, "acme.md", text)
    with pytest.raises(DataFormatError) as excinfo:
        parse_brief(path)
    assert excinfo.value.column == "Success criteria"


def test_duplicate_field_is_rejected(tmp_path: Path) -> None:
    text = VALID_BRIEF.replace(
        "- **Primary metric** Cost per first fulfilled order.",
        "- **Primary metric** Cost per first fulfilled order.\n"
        "- **Primary metric** Something else.",
    )
    path = write_brief(tmp_path, "acme.md", text)
    with pytest.raises(DataFormatError):
        parse_brief(path)


def test_missing_title_is_rejected(tmp_path: Path) -> None:
    path = write_brief(tmp_path, "acme.md", VALID_BRIEF.replace("# Acme", "Acme"))
    with pytest.raises(DataFormatError):
        parse_brief(path)


def test_bad_usd_amount_is_rejected(tmp_path: Path) -> None:
    text = VALID_BRIEF.replace("USD 1,200", "USD lots")
    path = write_brief(tmp_path, "acme.md", text)
    with pytest.raises(DataFormatError) as excinfo:
        parse_brief(path)
    assert excinfo.value.column == "Total budget"


def test_campaign_id_must_be_in_backticks(tmp_path: Path) -> None:
    text = VALID_BRIEF.replace("`campaign_01`", "campaign_01")
    path = write_brief(tmp_path, "acme.md", text)
    with pytest.raises(DataFormatError) as excinfo:
        parse_brief(path)
    assert excinfo.value.column == "Campaign ID"


# --------------------------------------------------------------------------
# directory loading
# --------------------------------------------------------------------------


def test_load_briefs_returns_mapping_by_campaign(tmp_path: Path) -> None:
    write_brief(tmp_path, "acme.md", VALID_BRIEF)
    second = VALID_BRIEF.replace("campaign_01", "campaign_02").replace(
        "# Acme", "# Beta"
    )
    write_brief(tmp_path, "beta.md", second)

    briefs = load_briefs(tmp_path)
    assert list(briefs) == ["campaign_01", "campaign_02"]
    assert briefs["campaign_02"].title.startswith("Beta")


def test_load_briefs_rejects_duplicate_campaign_id(tmp_path: Path) -> None:
    write_brief(tmp_path, "acme.md", VALID_BRIEF)
    write_brief(tmp_path, "copy.md", VALID_BRIEF)
    with pytest.raises(DataFormatError) as excinfo:
        load_briefs(tmp_path)
    assert excinfo.value.column == "Campaign ID"
    assert "duplicate" in str(excinfo.value)


def test_load_briefs_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(DatasetNotFoundError):
        load_briefs(tmp_path / "absent")


def test_load_briefs_empty_directory(tmp_path: Path) -> None:
    (tmp_path / "briefs").mkdir()
    with pytest.raises(DatasetNotFoundError):
        load_briefs(tmp_path / "briefs")
