"""Shared fixtures for the metric-layer tests.

Real-data tests need the competition dataset, which lives outside this
repository. Point ``ORCHESTRATE_DATASET`` at it to run them; otherwise those
tests skip with a clear message. The data layer's own tests use hand-written
fixtures and do not need this.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from orchestrate.data.store import DatasetStore
from orchestrate.metrics import build_dataset_metrics


@pytest.fixture(scope="session")
def dataset_root() -> Path:
    value = os.environ.get("ORCHESTRATE_DATASET")
    if not value:
        pytest.skip(
            "set ORCHESTRATE_DATASET to the dataset directory to run real-data tests"
        )
    path = Path(value)
    if not path.is_dir():
        pytest.skip(f"dataset directory not found: {path}")
    return path


@pytest.fixture(scope="session")
def store(dataset_root: Path) -> DatasetStore:
    return DatasetStore.load(dataset_root)


@pytest.fixture(scope="session")
def scored_metrics(store: DatasetStore):
    return build_dataset_metrics(store, source="scored")


@pytest.fixture(scope="session")
def sample_metrics(store: DatasetStore):
    return build_dataset_metrics(store, source="sample")
