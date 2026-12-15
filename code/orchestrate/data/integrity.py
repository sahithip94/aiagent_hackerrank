"""Relationship and shape checks over a fully loaded dataset.

This module never changes data and never decides what a campaign should do. It
answers one question: "is this dataset coherent enough to reason about?"

Why three severities instead of pass/fail
-----------------------------------------
* ``error`` means the data contradicts itself or the documented contract: a
  delivery points at a scope that does not exist, a request has no brief, a
  media path escapes the dataset, or two rows claim the same key. Loading stops
  because any downstream number would be built on a broken link.
* ``warning`` means the data is shaped unusually but is still usable: a
  comparison has fewer than two arms, a limit became effective after it was
  reported, or a media file is missing. Warning findings are recorded and shown;
  they do not stop loading. The decision layer decides what to do with them.
* ``info`` is an observed, expected fact worth surfacing (an eligible scope with
  a zero cap, a table's row count). It is not a problem.

Each finding is emitted once per check with a bounded list of example IDs, so a
systemic issue produces one readable line instead of thousands.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

from orchestrate.data.errors import DataIntegrityError, UnsafeMediaPathError
from orchestrate.data.media import split_media_paths

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids an import cycle
    from orchestrate.data.store import DatasetStore

_EXAMPLE_LIMIT = 10
_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


@dataclass(frozen=True, slots=True)
class Finding:
    """One observed integrity fact."""

    severity: str
    check: str
    message: str
    source_ids: tuple[str, ...] = ()

    @property
    def is_error(self) -> bool:
        return self.severity == "error"

    def line(self) -> str:
        return f"[{self.severity.upper()}] {self.check}: {self.message}"


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    """Every finding plus the row counts observed while loading."""

    findings: tuple[Finding, ...]
    stats: tuple[tuple[str, int], ...]

    @property
    def errors(self) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.is_error)

    @property
    def warnings(self) -> tuple[Finding, ...]:
        return tuple(
            finding for finding in self.findings if finding.severity == "warning"
        )

    @property
    def infos(self) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.severity == "info")

    def has_errors(self) -> bool:
        return any(finding.is_error for finding in self.findings)

    def stat(self, name: str) -> int:
        for stat_name, value in self.stats:
            if stat_name == name:
                return value
        raise KeyError(name)

    def raise_if_errors(self) -> None:
        """Raise one aggregate error if any finding has ``error`` severity.

        The report stays available on the exception as ``report`` so a caller
        can print every finding, not just the summary in the message.
        """
        errors = self.errors
        if not errors:
            return
        shown = "; ".join(
            f"{finding.check}: {finding.message}" for finding in errors[:5]
        )
        if len(errors) > 5:
            shown += f"; ... and {len(errors) - 5} more"
        error = DataIntegrityError(
            check="dataset_integrity",
            detail=f"{len(errors)} integrity error(s): {shown}",
            source_ids=tuple(
                record_id
                for finding in errors
                for record_id in finding.source_ids[:_EXAMPLE_LIMIT]
            ),
        )
        error.report = self  # type: ignore[attr-defined]
        raise error

    def to_lines(self) -> tuple[str, ...]:
        lines = [finding.line() for finding in self.findings]
        if self.stats:
            rendered = ", ".join(f"{name}={value}" for name, value in self.stats)
            lines.append(f"[INFO] row_counts: {rendered}")
        return tuple(lines)

    def summary(self) -> str:
        return (
            f"{len(self.errors)} error(s), {len(self.warnings)} warning(s), "
            f"{len(self.infos)} info finding(s)"
        )


class _Findings:
    """Mutable collector used while checking; frozen into a report at the end."""

    def __init__(self) -> None:
        self._items: list[Finding] = []

    def add(
        self,
        severity: str,
        check: str,
        message: str,
        source_ids: Iterable[str] = (),
    ) -> None:
        self._items.append(
            Finding(
                severity=severity,
                check=check,
                message=message,
                source_ids=tuple(source_ids),
            )
        )

    def missing(
        self,
        severity: str,
        check: str,
        subject: str,
        target: str,
        records: list[tuple[str, str]],
    ) -> None:
        """Emit one finding for a set of ``(record_id, missing_id)`` pairs."""
        if not records:
            return
        examples = ", ".join(
            f"{record_id} -> {missing_id}" for record_id, missing_id in records[:_EXAMPLE_LIMIT]
        )
        suffix = (
            f"; showing {_EXAMPLE_LIMIT} of {len(records)}"
            if len(records) > _EXAMPLE_LIMIT
            else ""
        )
        self.add(
            severity,
            check,
            f"{len(records)} {subject} reference a nonexistent {target} "
            f"({examples}{suffix})",
            (record_id for record_id, _ in records),
        )

    def frozen(self) -> tuple[Finding, ...]:
        ordered = sorted(
            self._items,
            key=lambda finding: (
                _SEVERITY_ORDER[finding.severity],
                finding.check,
                finding.message,
            ),
        )
        return tuple(ordered)


def _check_requests(store: DatasetStore, findings: _Findings) -> None:
    missing_brief: list[tuple[str, str]] = []
    for request in (*store.requests.all(), *(store.sample_requests.all() if store.sample_requests else ())):
        if request.campaign_id not in store.briefs:
            missing_brief.append((request.case_id, request.campaign_id))
    findings.missing(
        "error",
        "request_brief_missing",
        "request(s)",
        "campaign brief",
        missing_brief,
    )


def _check_scopes(store: DatasetStore, findings: _Findings) -> None:
    known_cases = set(store.requests.all_ids())
    if store.sample_requests is not None:
        known_cases.update(store.sample_requests.all_ids())

    missing_case: list[tuple[str, str]] = []
    for scope in store.scopes.all():
        if scope.case_id is not None and scope.case_id not in known_cases:
            missing_case.append((scope.scope_id, scope.case_id))
    findings.missing(
        "error", "scope_case_missing", "scope(s)", "marketing request", missing_case
    )

    zero_cap = [
        scope.scope_id
        for scope in store.scopes.all()
        if scope.case_id is not None and scope.eligible and scope.max_spend_usd == 0
    ]
    if zero_cap:
        findings.add(
            "info",
            "eligible_scope_zero_cap",
            f"{len(zero_cap)} eligible scope(s) have a $0 placement cap; "
            "eligibility does not imply fundability",
            zero_cap,
        )


def _check_ads(store: DatasetStore, findings: _Findings) -> None:
    missing_campaign: list[tuple[str, str]] = []
    for ad in store.ads.all():
        if ad.campaign_id not in store.briefs:
            missing_campaign.append((ad.ad_id, ad.campaign_id))
    findings.missing(
        "error", "ad_campaign_missing", "ad(s)", "campaign brief", missing_campaign
    )


def _check_delivery_links(store: DatasetStore, findings: _Findings) -> None:
    missing_scope: list[tuple[str, str]] = []
    missing_ad: list[tuple[str, str]] = []
    for delivery in store.deliveries.all():
        if delivery.scope_id not in store.scopes:
            missing_scope.append((delivery.delivery_id, delivery.scope_id))
        if delivery.ad_id not in store.ads:
            missing_ad.append((delivery.delivery_id, delivery.ad_id))
    findings.missing(
        "error", "delivery_scope_missing", "delivery record(s)", "scope", missing_scope
    )
    findings.missing(
        "error", "delivery_ad_missing", "delivery record(s)", "ad", missing_ad
    )


def _check_report_links(store: DatasetStore, findings: _Findings) -> None:
    missing: list[tuple[str, str]] = []
    for report in store.outcomes.all():
        if report.delivery_id not in store.deliveries:
            missing.append((report.report_id, report.delivery_id))
    findings.missing(
        "error",
        "outcome_delivery_missing",
        "outcome report(s)",
        "delivery record",
        missing,
    )

    missing = []
    for report in store.secondary.all():
        if report.delivery_id not in store.deliveries:
            missing.append((report.report_id, report.delivery_id))
    findings.missing(
        "error",
        "secondary_delivery_missing",
        "secondary report(s)",
        "delivery record",
        missing,
    )

    missing = []
    for segment in store.video_segments.all():
        if segment.delivery_id not in store.deliveries:
            missing.append((segment.segment_report_id, segment.delivery_id))
    findings.missing(
        "error",
        "segment_delivery_missing",
        "video segment(s)",
        "delivery record",
        missing,
    )


def _check_comparisons(store: DatasetStore, findings: _Findings) -> None:
    missing_delivery: list[tuple[str, str]] = []
    single_arm: list[str] = []
    mixed_report_date: list[str] = []
    for row in store.comparisons.rows():
        if row.delivery_id not in store.deliveries:
            missing_delivery.append(
                (f"{row.comparison_id}/{row.arm_id}", row.delivery_id)
            )
    findings.missing(
        "error",
        "ab_test_delivery_missing",
        "A/B test row(s)",
        "delivery record",
        missing_delivery,
    )

    for group in store.comparisons.all():
        if group.distinct_arm_count < 2:
            single_arm.append(group.comparison_id)
        if len(group.reported_on) > 1:
            mixed_report_date.append(group.comparison_id)
    if single_arm:
        findings.add(
            "warning",
            "comparison_fewer_than_two_arms",
            f"{len(single_arm)} comparison(s) have fewer than two distinct arms; "
            "no selection rule is applied here",
            single_arm,
        )
    if mixed_report_date:
        findings.add(
            "warning",
            "comparison_reported_on_disagrees",
            f"{len(mixed_report_date)} comparison(s) have arms with different "
            "reported_on dates; the cutoff filter must account for each row",
            mixed_report_date,
        )


def _check_ad_limits(store: DatasetStore, findings: _Findings) -> None:
    missing_scope: list[tuple[str, str]] = []
    missing_ad: list[tuple[str, str]] = []
    effective_after_report: list[str] = []
    for limit in store.ad_limits.all():
        if limit.scope_id not in store.scopes:
            missing_scope.append((limit.limit_id, limit.scope_id))
        if limit.ad_id not in store.ads:
            missing_ad.append((limit.limit_id, limit.ad_id))
        if limit.effective_on > limit.reported_on:
            effective_after_report.append(limit.limit_id)
    findings.missing(
        "error", "ad_limit_scope_missing", "ad limit(s)", "scope", missing_scope
    )
    findings.missing(
        "error", "ad_limit_ad_missing", "ad limit(s)", "ad", missing_ad
    )
    if effective_after_report:
        findings.add(
            "warning",
            "ad_limit_effective_after_report",
            f"{len(effective_after_report)} ad limit(s) have effective_on later "
            "than reported_on; the cutoff filter must use each date as stored",
            effective_after_report,
        )


def _check_secondary_math(store: DatasetStore, findings: _Findings) -> None:
    over_denominator: list[str] = []
    pending_without_settlement: list[str] = []
    for report in store.secondary.all():
        if (
            report.numerator is not None
            and report.numerator > report.denominator
        ):
            over_denominator.append(report.report_id)
        if report.numerator is None and report.settles_on is None:
            pending_without_settlement.append(report.report_id)
    if over_denominator:
        findings.add(
            "error",
            "secondary_numerator_exceeds_denominator",
            f"{len(over_denominator)} secondary report(s) have numerator greater "
            "than denominator",
            over_denominator,
        )
    if pending_without_settlement:
        findings.add(
            "warning",
            "secondary_pending_without_settlement",
            f"{len(pending_without_settlement)} secondary report(s) have no "
            "numerator and no settles_on date",
            pending_without_settlement,
        )


def _check_segments(store: DatasetStore, findings: _Findings) -> None:
    regressed: list[str] = []
    for segment in store.video_segments.all():
        if segment.playbacks_at_end > segment.playbacks_at_start:
            regressed.append(segment.segment_report_id)
    if regressed:
        findings.add(
            "warning",
            "segment_playbacks_increase",
            f"{len(regressed)} video segment(s) end with more playbacks than they "
            "started with",
            regressed,
        )


def _check_media(store: DatasetStore, findings: _Findings) -> None:
    unsafe: list[tuple[str, str]] = []
    missing: list[tuple[str, str]] = []
    referenced = 0
    for ad in store.ads.all():
        for entry in split_media_paths(ad.media_path):
            referenced += 1
            try:
                resolved = store.media.resolve(entry)
            except UnsafeMediaPathError:
                unsafe.append((ad.ad_id, entry))
                continue
            if not resolved.is_file():
                missing.append((ad.ad_id, entry))
    if unsafe:
        findings.add(
            "error",
            "media_path_unsafe",
            f"{len(unsafe)} media path(s) escape or misuse the media directory",
            (f"{ad_id}: {path}" for ad_id, path in unsafe),
        )
    if missing:
        findings.add(
            "warning",
            "media_file_missing",
            f"{len(missing)} referenced media file(s) do not exist on disk",
            (f"{ad_id}: {path}" for ad_id, path in missing),
        )
    findings.add(
        "info",
        "media_reference_count",
        f"{referenced} media path reference(s) across {len(store.ads)} ad(s)",
    )


def _check_case_coverage(store: DatasetStore, findings: _Findings) -> None:
    requests = list(store.requests.all())
    if store.sample_requests is not None:
        requests.extend(store.sample_requests.all())

    no_scopes: list[str] = []
    no_eligible: list[str] = []
    for request in requests:
        scopes = store.scopes.for_case(request.case_id)
        if not scopes:
            no_scopes.append(request.case_id)
        elif not any(scope.eligible for scope in scopes):
            no_eligible.append(request.case_id)
    if no_scopes:
        findings.add(
            "warning",
            "case_has_no_scopes",
            f"{len(no_scopes)} case(s) have no audience/placement rows",
            no_scopes,
        )
    if no_eligible:
        findings.add(
            "warning",
            "case_has_no_eligible_scope",
            f"{len(no_eligible)} case(s) have no eligible scope; the decision "
            "layer must treat them as unanswerable",
            no_eligible,
        )


def validate_dataset(store: DatasetStore) -> IntegrityReport:
    """Run every check and return the findings plus row counts.

    This function only reads repositories. It is called once at load time by
    :class:`~orchestrate.data.store.DatasetStore`; severity handling belongs to
    the caller.
    """
    findings = _Findings()

    _check_requests(store, findings)
    _check_scopes(store, findings)
    _check_ads(store, findings)
    _check_delivery_links(store, findings)
    _check_report_links(store, findings)
    _check_comparisons(store, findings)
    _check_ad_limits(store, findings)
    _check_secondary_math(store, findings)
    _check_segments(store, findings)
    _check_media(store, findings)
    _check_case_coverage(store, findings)

    stats: list[tuple[str, int]] = [
        ("requests", len(store.requests)),
        ("sample_requests", len(store.sample_requests) if store.sample_requests else 0),
        ("scopes", len(store.scopes)),
        ("scopes_client", len(store.scopes.all()) - len(store.scopes.peer_scopes())),
        ("scopes_peer", len(store.scopes.peer_scopes())),
        ("ads", len(store.ads)),
        ("deliveries", len(store.deliveries)),
        ("outcome_reports", len(store.outcomes)),
        ("secondary_reports", len(store.secondary)),
        ("comparisons", len(store.comparisons)),
        ("ab_test_rows", len(store.comparisons.rows())),
        ("video_segments", len(store.video_segments)),
        ("ad_limits", len(store.ad_limits)),
        ("briefs", len(store.briefs)),
    ]
    return IntegrityReport(findings=findings.frozen(), stats=tuple(stats))
