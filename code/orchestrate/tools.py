"""Thin read-only facade over the data layer and the completed stages.

The agent calls these functions instead of reaching into modules directly. Each
one delegates; there is no metric, allocation or plan logic here, and nothing
is cached or written. The dataset is opened read-only from the path given by
the caller and is never copied into the solution.
"""

from __future__ import annotations

from pathlib import Path

from orchestrate.allocation import AllocationPlan, build_allocation
from orchestrate.data import CampaignBrief, CaseBundle, DatasetStore
from orchestrate.metrics import CaseMetrics, build_case_metrics
from orchestrate.plan import FinalRow, build_final_row, final_row_to_output


def open_dataset(data_dir: str | Path) -> DatasetStore:
    """Load and validate the external dataset (read-only)."""
    return DatasetStore.load(data_dir)


def request_ids(
    store: DatasetStore, *, source: str = "scored"
) -> tuple[str, ...]:
    """Case IDs for one request file, in request-file order."""
    return store.case_ids() if source == "scored" else store.sample_case_ids()


def load_case(
    store: DatasetStore, case_id: str, *, source: str = "scored"
) -> CaseBundle:
    """Assemble the evidence bundle for one request."""
    return store.bundle(case_id, source=source)


def brief_for(store: DatasetStore, campaign_id: str) -> CampaignBrief:
    """The campaign brief shared by every request of a campaign."""
    return store.briefs[campaign_id]


def case_metrics(bundle: CaseBundle) -> CaseMetrics:
    """Stage 4A: metric values, statuses and evidence audit."""
    return build_case_metrics(bundle)


def allocation(
    bundle: CaseBundle, metrics: CaseMetrics | None = None
) -> AllocationPlan:
    """Stage 4B: funded pairs and unallocated budget."""
    return build_allocation(bundle, metrics)


def final_row(
    bundle: CaseBundle,
    metrics: CaseMetrics | None = None,
    plan: AllocationPlan | None = None,
) -> FinalRow:
    """Stage 4C: the validated eight-field plan."""
    return build_final_row(bundle, metrics, plan)


def output_record(row: FinalRow) -> dict[str, str]:
    """Serialize a final row to the eight contract columns."""
    return final_row_to_output(row)
