"""Placeholder tests for the project foundation.

These tests make no assumptions about the campaign agent. They only verify that
the solution package and entry point can be imported.
"""

import sys
from pathlib import Path

# Make code/main.py and the code/orchestrate package importable.
CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

import main as entrypoint  # noqa: E402
import orchestrate  # noqa: E402


def test_package_imports() -> None:
    assert orchestrate.__name__ == "orchestrate"


def test_main_is_callable() -> None:
    assert callable(entrypoint.main)
