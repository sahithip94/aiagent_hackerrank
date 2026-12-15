"""Configuration, CSV writing, trace writing and logging.

This module is the only place that knows about the filesystem layout of a run:

* ``output.csv`` goes to the repository root by default (the current working
  directory, which is where the documented command runs),
* traces go to ``code/traces/`` (``code/traces/sample/`` for a sample run),
* the dataset path comes from ``--data-dir`` or ``ORCHESTRATE_DATA_DIR``; the
  dataset is never copied into the solution.

The CSV writer enforces the output contract's header, one row per case, UTF-8,
LF line endings and compact JSON cells (the JSON text is produced upstream and
is written unchanged).
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from orchestrate.plan.row import HEADER

DEFAULT_SOURCE = "scored"
DEFAULT_LOG_LEVEL = "INFO"


@dataclass(frozen=True, slots=True)
class RunConfig:
    """Everything one run needs, resolved from CLI arguments and environment."""

    dataset_dir: Path
    output_path: Path
    traces_dir: Path
    source: str
    log_level: str


def code_dir() -> Path:
    """The ``code/`` directory that contains this package."""
    return Path(__file__).resolve().parents[1]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Generate one campaign plan per marketing request.",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Dataset directory (defaults to ORCHESTRATE_DATA_DIR).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Output CSV path (defaults to output.csv in the current directory).",
    )
    parser.add_argument(
        "--traces-dir",
        default=None,
        help="Trace directory (defaults to code/traces, or code/traces/sample).",
    )
    parser.add_argument(
        "--source",
        choices=("scored", "sample"),
        default=DEFAULT_SOURCE,
        help="Which request file to run (default: scored).",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL),
        help="Logging level (default: LOG_LEVEL or INFO).",
    )
    return parser


def resolve_config(argv: list[str] | None = None) -> RunConfig:
    """Parse arguments and environment into a :class:`RunConfig`."""
    parser = build_parser()
    args = parser.parse_args(argv)

    data_dir = args.data_dir or os.environ.get("ORCHESTRATE_DATA_DIR")
    if not data_dir:
        parser.error("--data-dir or ORCHESTRATE_DATA_DIR is required")

    traces = args.traces_dir
    if traces is None:
        base = code_dir() / "traces"
        traces = base / "sample" if args.source == "sample" else base

    return RunConfig(
        dataset_dir=Path(data_dir),
        output_path=Path(args.output) if args.output else Path.cwd() / "output.csv",
        traces_dir=Path(traces),
        source=args.source,
        log_level=args.log_level,
    )


def configure_logging(level: str) -> logging.Logger:
    """Configure stderr logging and return the solution logger."""
    numeric = getattr(logging, str(level).upper(), None)
    if not isinstance(numeric, int):
        numeric = logging.INFO
    logging.basicConfig(
        level=numeric,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )
    logging.getLogger("google_genai").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return logging.getLogger("orchestrate")


def write_output_csv(
    path: str | Path, rows: Iterable[Mapping[str, str]]
) -> int:
    """Write ``output.csv`` atomically and return the number of data rows.

    Raises ``ValueError`` for a duplicate ``case_id``, a missing column or an
    extra column. An invalid CSV is never left behind: the temporary file is
    replaced only after every row was written.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    seen: set[str] = set()
    count = 0
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=list(HEADER),
                lineterminator="\n",
                extrasaction="raise",
            )
            writer.writeheader()
            for row in rows:
                case_id = row["case_id"]
                if case_id in seen:
                    raise ValueError(f"duplicate case_id in output: {case_id}")
                seen.add(case_id)
                keys = set(row)
                if keys != set(HEADER):
                    raise ValueError(
                        "row columns do not match the output contract: "
                        f"missing={sorted(set(HEADER) - keys)}, "
                        f"extra={sorted(keys - set(HEADER))}"
                    )
                writer.writerow(row)
                count += 1
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return count


def write_trace(
    directory: str | Path, *, case_id: str, payload_json: str
) -> Path:
    """Write one case trace as ``<case_id>.json`` and return its path.

    The payload must already be valid JSON; it is validated before writing so a
    broken trace is never left on disk.
    """
    json.loads(payload_json)
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{case_id}.json"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload_json)
        if not payload_json.endswith("\n"):
            handle.write("\n")
    return path


def jsonable(value):
    """Convert Decimals, dates and tuples into deterministic JSON values.

    ``Decimal`` becomes its exact decimal string, never a float.
    """
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value
