"""Public surface of the data-retrieval layer.

Later stages should import from ``orchestrate.data`` rather than reaching into
private modules. This file is the stable entry point: errors, value types, the
media gate, the eager loader, and the case bundle.
"""

from __future__ import annotations

from orchestrate.data.briefs import load_briefs, parse_brief
from orchestrate.data.bundle import CaseBundle, assemble_case
from orchestrate.data.csv_source import (
    REQUEST_COLUMNS,
    load_requests,
    load_sample_requests,
)
from orchestrate.data.errors import (
    ColumnMismatchError,
    DataFormatError,
    DataIntegrityError,
    DataLayerError,
    DatasetNotFoundError,
    DuplicateRecordError,
    RecordNotFoundError,
    SchemaMismatchError,
    TableNotFoundError,
    UnexpectedRowCountError,
    UnsafeMediaPathError,
)
from orchestrate.data.integrity import Finding, IntegrityReport, validate_dataset
from orchestrate.data.media import MediaResolver, split_media_paths
from orchestrate.data.models import (
    AbTestRow,
    Ad,
    AdLimit,
    CampaignBrief,
    CaseScope,
    ComparisonArm,
    ComparisonGroup,
    Delivery,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
    SourceRef,
    VideoSegment,
)
from orchestrate.data.repositories import (
    AbTestRepository,
    AdLimitRepository,
    AdRepository,
    CaseScopeRepository,
    DeliveryRepository,
    OutcomeRepository,
    RequestRepository,
    SecondaryRepository,
    VideoSegmentRepository,
)
from orchestrate.data.store import DatasetStore, load_dataset

__all__ = [
    "AbTestRepository",
    "AbTestRow",
    "Ad",
    "AdLimit",
    "AdLimitRepository",
    "AdRepository",
    "CampaignBrief",
    "CaseBundle",
    "CaseScope",
    "CaseScopeRepository",
    "ColumnMismatchError",
    "ComparisonArm",
    "ComparisonGroup",
    "DataFormatError",
    "DataIntegrityError",
    "DataLayerError",
    "DatasetNotFoundError",
    "DatasetStore",
    "Delivery",
    "DeliveryRepository",
    "DuplicateRecordError",
    "Finding",
    "IntegrityReport",
    "MarketingRequest",
    "MediaResolver",
    "OutcomeReport",
    "OutcomeRepository",
    "REQUEST_COLUMNS",
    "RecordNotFoundError",
    "RequestRepository",
    "SchemaMismatchError",
    "SecondaryReport",
    "SecondaryRepository",
    "SourceRef",
    "TableNotFoundError",
    "UnexpectedRowCountError",
    "UnsafeMediaPathError",
    "VideoSegment",
    "VideoSegmentRepository",
    "assemble_case",
    "load_briefs",
    "load_dataset",
    "load_requests",
    "load_sample_requests",
    "parse_brief",
    "split_media_paths",
    "validate_dataset",
]
