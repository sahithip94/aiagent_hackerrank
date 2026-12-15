"""Parse campaign briefs from Markdown into one typed record per campaign.

Why a parser instead of reading the text at decision time
--------------------------------------------------------
The brief holds the client's own words for the primary metric, the qualifying
outcome, the budget, the testing allowance, and the deadline rule. Turning it
into named fields once means later stages cannot accidentally use, say, the
testing allowance as the total budget.

The parser is strict about the six required fields because a missing budget or
outcome definition would make every downstream number meaningless. The raw
section text is preserved on the record, so wording the parser does not need is
not lost.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from orchestrate.data.errors import DataFormatError, DatasetNotFoundError
from orchestrate.data.models import CampaignBrief

_BULLET = re.compile(r"^-\s+\*\*(?P<label>[^*]+?)\*\*\s*(?P<value>.*)$")
_CAMPAIGN_ID = re.compile(r"`([A-Za-z0-9_]+)`")
_USD = re.compile(r"USD\s*([0-9][0-9,]*(?:\.[0-9]+)?)")

_REQUIRED_FIELDS = (
    "Campaign ID",
    "Primary metric",
    "Qualifying outcome",
    "Total budget",
    "Testing allowance",
    "Decision deadline",
)

_ABOUT_HEADING = "What the campaign is about"
_REQUIRED_HEADINGS = (_ABOUT_HEADING, "Success criteria", "Budget")


def _error(
    source: str, field: str | None, reason: str, value: object = None
) -> DataFormatError:
    return DataFormatError(
        source=source,
        column=field,
        value=value,
        reason=reason,
    )


def _split_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def parse_brief(path: str | Path) -> CampaignBrief:
    """Parse one brief file.

    Raises
    ------
    DataFormatError
        If the title, a required section, a required field, or a USD amount is
        missing or malformed.
    """
    brief_path = Path(path)
    source = brief_path.name
    text = brief_path.read_text(encoding="utf-8")

    title = ""
    heading = ""
    body: list[str] = []
    sections: list[tuple[str, str]] = []
    fields: dict[str, str] = {}

    def flush() -> None:
        if heading or body:
            sections.append((heading, "\n".join(body).strip()))

    for line in _split_lines(text):
        stripped = line.rstrip()
        if stripped.startswith("## "):
            flush()
            heading = stripped[3:].strip()
            body = []
            continue
        if stripped.startswith("# ") and not title:
            title = stripped[2:].strip()
            continue
        body.append(stripped)
        match = _BULLET.match(stripped)
        if match:
            label = match.group("label").strip()
            value = match.group("value").strip()
            if label in fields:
                raise _error(
                    source,
                    label,
                    "duplicate field in brief",
                    value,
                )
            fields[label] = value
    flush()

    if not title:
        raise _error(source, None, "brief has no '# ' title line")

    section_map = {name: content for name, content in sections}
    for required_heading in _REQUIRED_HEADINGS:
        if required_heading not in section_map:
            raise _error(
                source,
                required_heading,
                "required brief section is missing",
                sorted(name for name, _ in sections if name),
            )

    for field in _REQUIRED_FIELDS:
        if field not in fields:
            raise _error(source, field, "required brief field is missing")

    id_match = _CAMPAIGN_ID.search(fields["Campaign ID"])
    if not id_match:
        raise _error(
            source,
            "Campaign ID",
            "expected a campaign ID inside backticks",
            fields["Campaign ID"],
        )

    def usd(field: str) -> Decimal:
        match = _USD.search(fields[field])
        if not match:
            raise _error(
                source,
                field,
                "expected an amount written as 'USD <number>'",
                fields[field],
            )
        try:
            return Decimal(match.group(1).replace(",", ""))
        except InvalidOperation as exc:  # pragma: no cover - regex guards this
            raise _error(
                source, field, "expected a numeric USD amount", fields[field]
            ) from exc

    return CampaignBrief(
        campaign_id=id_match.group(1),
        title=title,
        about=section_map[_ABOUT_HEADING],
        primary_metric=fields["Primary metric"],
        qualifying_outcome=fields["Qualifying outcome"],
        total_budget_usd=usd("Total budget"),
        testing_allowance_usd=usd("Testing allowance"),
        decision_deadline_rule=fields["Decision deadline"],
        sections=tuple(sections),
        source_path=brief_path.name,
    )


def load_briefs(directory: str | Path) -> dict[str, CampaignBrief]:
    """Parse every ``*.md`` brief in a directory.

    Returns a mapping keyed by ``campaign_id``. Duplicate campaign IDs across
    files are an error: silently overwriting one brief would make the budget
    depend on file order.
    """
    briefs_dir = Path(directory)
    if not briefs_dir.is_dir():
        raise DatasetNotFoundError(briefs_dir, "campaign briefs directory is missing")

    files = sorted(briefs_dir.glob("*.md"))
    if not files:
        raise DatasetNotFoundError(briefs_dir, "no briefs (*.md) found")

    briefs: dict[str, CampaignBrief] = {}
    for file_path in files:
        brief = parse_brief(file_path)
        if brief.campaign_id in briefs:
            previous = briefs[brief.campaign_id]
            raise _error(
                file_path.name,
                "Campaign ID",
                (
                    f"duplicate campaign ID; already defined in "
                    f"{previous.source_path}"
                ),
                brief.campaign_id,
            )
        briefs[brief.campaign_id] = brief
    return dict(sorted(briefs.items()))
