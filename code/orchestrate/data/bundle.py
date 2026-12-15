"""Assemble everything one request may look at, using explicit IDs only.

The bundle is the hand-off point between retrieval and reasoning. Stage 4
receives a :class:`CaseBundle` and filters it (by ``as_of``, eligibility, and
caps); this module only gathers the rows that belong to the request and keeps
them separated by role.

What is included and why
------------------------
* The request row and its campaign brief.
* The case's own scopes, and the peer scopes that this campaign's competitor
  creatives ran on. Peer scopes have ``case_id = NULL``; they are tied to a
  campaign through the deliveries of that campaign's ``peer`` ads, so that is
  exactly how they are found here.
* Every ad of the campaign, split into client and peer creatives.
* Deliveries on the case's scopes (``client_deliveries``) and deliveries on the
  campaign's peer scopes (``peer_deliveries``).
* Everything keyed by those delivery IDs: outcome reports, secondary reports,
  video segments, and A/B comparisons.
* Ad limits for the (bundle scope, campaign ad) pairs.

Nothing is filtered and nothing is aggregated. No rate, cost, or "latest
report" decision is made here.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from orchestrate.data.errors import DataIntegrityError
from orchestrate.data.models import (
    Ad,
    AdLimit,
    CampaignBrief,
    CaseScope,
    ComparisonGroup,
    Delivery,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
    VideoSegment,
)

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids an import cycle
    from orchestrate.data.store import DatasetStore

T = TypeVar("T")


def _dedupe(items: Iterable[T], key: Callable[[T], str]) -> list[T]:
    seen: set[str] = set()
    kept: list[T] = []
    for item in items:
        identifier = key(item)
        if identifier in seen:
            continue
        seen.add(identifier)
        kept.append(item)
    return kept


@dataclass(frozen=True, slots=True)
class CaseBundle:
    """Every record the retrieval layer associates with one request."""

    request: MarketingRequest
    brief: CampaignBrief
    scopes: tuple[CaseScope, ...]
    peer_scopes: tuple[CaseScope, ...]
    ads: tuple[Ad, ...]
    client_ads: tuple[Ad, ...]
    peer_ads: tuple[Ad, ...]
    client_deliveries: tuple[Delivery, ...]
    peer_deliveries: tuple[Delivery, ...]
    outcome_reports: tuple[OutcomeReport, ...]
    secondary_reports: tuple[SecondaryReport, ...]
    comparisons: tuple[ComparisonGroup, ...]
    video_segments: tuple[VideoSegment, ...]
    ad_limits: tuple[AdLimit, ...]

    @property
    def deliveries(self) -> tuple[Delivery, ...]:
        """Client and peer deliveries in one deterministic order."""
        return tuple(
            sorted(
                (*self.client_deliveries, *self.peer_deliveries),
                key=lambda delivery: (delivery.delivery_date, delivery.delivery_id),
            )
        )

    @property
    def delivery_ids(self) -> tuple[str, ...]:
        return tuple(delivery.delivery_id for delivery in self.deliveries)

    @property
    def scope_ids(self) -> tuple[str, ...]:
        return tuple(scope.scope_id for scope in self.scopes)


def assemble_case(store: DatasetStore, request: MarketingRequest) -> CaseBundle:
    """Gather the bundle for one request.

    The repositories are all in-memory lookups, so this is a handful of dict
    reads plus small loops over the campaign's ads.
    """
    brief = store.briefs.get(request.campaign_id)
    if brief is None:
        raise DataIntegrityError(
            check="bundle_brief_missing",
            detail=(
                f"campaign {request.campaign_id!r} (case {request.case_id!r}) "
                "has no brief"
            ),
            source_ids=(request.case_id, request.campaign_id),
        )

    scopes = tuple(
        sorted(store.scopes.for_case(request.case_id), key=lambda scope: scope.scope_id)
    )
    ads = tuple(
        sorted(
            store.ads.for_campaign(request.campaign_id), key=lambda ad: ad.ad_id
        )
    )
    client_ads = tuple(ad for ad in ads if ad.ad_source == "campaign")
    peer_ads = tuple(ad for ad in ads if ad.ad_source == "peer")

    client_deliveries = [
        delivery
        for scope in scopes
        for delivery in store.deliveries.for_scope(scope.scope_id)
    ]

    peer_scope_ids = {
        delivery.scope_id
        for ad in peer_ads
        for delivery in store.deliveries.for_ad(ad.ad_id)
        if (scope := store.scopes.find(delivery.scope_id)) is not None
        and scope.case_id is None
    }
    peer_scopes = tuple(
        sorted(
            (store.scopes.get(scope_id) for scope_id in peer_scope_ids),
            key=lambda scope: scope.scope_id,
        )
    )
    peer_deliveries = [
        delivery
        for scope in peer_scopes
        for delivery in store.deliveries.for_scope(scope.scope_id)
    ]

    deliveries = _dedupe(
        [*client_deliveries, *peer_deliveries],
        key=lambda delivery: delivery.delivery_id,
    )
    delivery_ids = {delivery.delivery_id for delivery in deliveries}

    outcome_reports = _dedupe(
        (
            report
            for delivery_id in delivery_ids
            for report in store.outcomes.for_delivery(delivery_id)
        ),
        key=lambda report: report.report_id,
    )
    secondary_reports = _dedupe(
        (
            report
            for delivery_id in delivery_ids
            for report in store.secondary.for_delivery(delivery_id)
        ),
        key=lambda report: report.report_id,
    )
    video_segments = _dedupe(
        (
            segment
            for delivery_id in delivery_ids
            for segment in store.video_segments.for_delivery(delivery_id)
        ),
        key=lambda segment: segment.segment_report_id,
    )
    comparisons = _dedupe(
        (
            group
            for delivery_id in delivery_ids
            for group in store.comparisons.for_delivery(delivery_id)
        ),
        key=lambda group: group.comparison_id,
    )

    bundle_scope_ids = {scope.scope_id for scope in (*scopes, *peer_scopes)}
    campaign_ad_ids = {ad.ad_id for ad in ads}
    ad_limits = _dedupe(
        (
            limit
            for scope_id in bundle_scope_ids
            for limit in store.ad_limits.for_scope(scope_id)
            if limit.ad_id in campaign_ad_ids
        ),
        key=lambda limit: limit.limit_id,
    )

    return CaseBundle(
        request=request,
        brief=brief,
        scopes=scopes,
        peer_scopes=peer_scopes,
        ads=ads,
        client_ads=client_ads,
        peer_ads=peer_ads,
        client_deliveries=tuple(
            sorted(
                client_deliveries,
                key=lambda delivery: (delivery.delivery_date, delivery.delivery_id),
            )
        ),
        peer_deliveries=tuple(
            sorted(
                peer_deliveries,
                key=lambda delivery: (delivery.delivery_date, delivery.delivery_id),
            )
        ),
        outcome_reports=tuple(
            sorted(
                outcome_reports,
                key=lambda report: (
                    report.delivery_id,
                    report.reported_on,
                    report.report_id,
                ),
            )
        ),
        secondary_reports=tuple(
            sorted(
                secondary_reports,
                key=lambda report: (
                    report.delivery_id,
                    report.reported_on,
                    report.report_id,
                ),
            )
        ),
        comparisons=tuple(
            sorted(comparisons, key=lambda group: group.comparison_id)
        ),
        video_segments=tuple(
            sorted(
                video_segments,
                key=lambda segment: (
                    segment.delivery_id,
                    segment.segment_start_ms,
                    segment.segment_report_id,
                ),
            )
        ),
        ad_limits=tuple(
            sorted(
                ad_limits,
                key=lambda limit: (
                    limit.scope_id,
                    limit.ad_id,
                    limit.effective_on,
                    limit.reported_on,
                    limit.limit_id,
                ),
            )
        ),
    )
