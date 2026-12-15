"""Citation index: every evidence ID must be real for this case and at cutoff.

Stage 4C writes prose and JSON that cite source records. This module is the
single gate between a claimed citation and the records the case actually owns:
an ID that is not in the index is a bug, never silently dropped.

What is citable
---------------
* the case ID itself,
* the case's client scopes,
* every ad of the campaign (client and peer; peer ads may be discussed as a
  benchmark but never as client outcome evidence),
* client delivery IDs,
* outcome and secondary reports on client deliveries published by ``as_of``,
* ad-limit rows on client scopes visible by ``as_of``,
* video segments on client deliveries published by ``as_of``,
* A/B comparison IDs whose rows are all published by ``as_of``.

Reports on peer deliveries and rows after the cutoff are deliberately not
citable.
"""

from __future__ import annotations

from dataclasses import dataclass

from orchestrate.data.bundle import CaseBundle


class CitationError(ValueError):
    """Raised when a citation does not resolve to a case record at cutoff."""


@dataclass(frozen=True, slots=True)
class CitationIndex:
    """The set of record IDs this case may cite."""

    case_id: str
    ids: frozenset[str]

    def has(self, source_id: str) -> bool:
        return source_id in self.ids

    def require(self, source_id: str) -> str:
        """Return the ID unchanged, or raise :class:`CitationError`."""
        if source_id not in self.ids:
            raise CitationError(
                f"{source_id!r} is not a citable record of {self.case_id} at cutoff"
            )
        return source_id


def build_citation_index(bundle: CaseBundle) -> CitationIndex:
    """Collect every record Stage 4C is allowed to cite for one case."""
    request = bundle.request
    as_of = request.as_of
    client_delivery_ids = {
        delivery.delivery_id for delivery in bundle.client_deliveries
    }
    scope_ids = {scope.scope_id for scope in bundle.scopes}

    ids: set[str] = {request.case_id}
    ids |= scope_ids
    ids |= {ad.ad_id for ad in bundle.ads}
    ids |= client_delivery_ids
    ids |= {
        report.report_id
        for report in bundle.outcome_reports
        if report.delivery_id in client_delivery_ids and report.reported_on <= as_of
    }
    ids |= {
        report.report_id
        for report in bundle.secondary_reports
        if report.delivery_id in client_delivery_ids and report.reported_on <= as_of
    }
    ids |= {
        limit.limit_id
        for limit in bundle.ad_limits
        if limit.scope_id in scope_ids
        and limit.effective_on <= as_of
        and limit.reported_on <= as_of
    }
    ids |= {
        segment.segment_report_id
        for segment in bundle.video_segments
        if segment.delivery_id in client_delivery_ids and segment.reported_on <= as_of
    }
    ids |= {
        group.comparison_id
        for group in bundle.comparisons
        if all(row.reported_on <= as_of for arm in group.arms for row in arm.rows)
    }
    return CitationIndex(case_id=request.case_id, ids=frozenset(ids))
