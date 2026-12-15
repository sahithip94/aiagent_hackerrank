"""Unified entry point for the Orchestrate campaign assistant.

One deterministic engine, several ways to drive it:

* **batch** (default) - every scored request becomes a row of ``output.csv``
  plus one trace per case;
* **conversation** (``--conversation``) - the multi-turn marketing assistant
  backed by Gemini, with automatic campaign discovery and context retention;
* **structured** (``--interpretation FILE``) - a supplied JSON interpretation;
* **interactive** (``--interactive``) - the single-case free-text harness.

``--offline`` makes the conversation use the deterministic interpretation path
without any model call. No API key is ever hardcoded; see ``.env.example``.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from orchestrate.agent import CampaignRunError, run_campaign
from orchestrate.data.errors import DataLayerError
from orchestrate.tools import open_dataset, output_record
from orchestrate.utils import (
    configure_logging,
    resolve_config,
    write_output_csv,
    write_trace,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Campaign assistant: batch, conversation or structured input.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--conversation",
        action="store_true",
        help="Interactive multi-turn conversation (Gemini, or --offline).",
    )
    mode.add_argument(
        "--interactive",
        action="store_true",
        help="Single-case free-text harness.",
    )
    mode.add_argument(
        "--interpretation",
        default=None,
        help="Structured interpretation JSON (path, or '-' for stdin).",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Conversation without any model call (deterministic interpretation).",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="Ask Gemini for one validated explanation of the decision.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Technical diagnostics on stderr.",
    )
    parser.add_argument(
        "--show-usage",
        action="store_true",
        help="Model token counts on stderr.",
    )
    parser.add_argument("--model", default=None, help="Gemini model override.")
    parser.add_argument(
        "--source-text",
        default=None,
        help="Original user text for exact source-quote checking.",
    )
    parser.add_argument(
        "--source",
        choices=("scored", "sample"),
        default="scored",
        help="Which request file to use (default: scored).",
    )
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--traces-dir", default=None)
    parser.add_argument(
        "--log-level", default=os.environ.get("LOG_LEVEL", "INFO")
    )
    return parser


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover - optional dependency
        return
    load_dotenv()


def _data_dir(args, parser: argparse.ArgumentParser) -> Path:
    value = args.data_dir or os.environ.get("ORCHESTRATE_DATA_DIR")
    if not value:
        parser.error("--data-dir or ORCHESTRATE_DATA_DIR is required")
    return Path(value)


def _run_batch(argv: list[str] | None) -> int:
    config = resolve_config(argv)
    logger = configure_logging(config.log_level)

    if not config.dataset_dir.is_dir():
        logger.error("dataset directory not found: %s", config.dataset_dir)
        return 2
    try:
        store = open_dataset(config.dataset_dir)
    except DataLayerError as error:
        logger.error("cannot load dataset: %s", error)
        return 2

    try:
        run = run_campaign(store, source=config.source)
    except CampaignRunError as error:
        logger.error("campaign run failed: %s", error)
        return 1

    try:
        # Traces first: the CSV is the submission artifact and is written last.
        traces = [
            write_trace(
                config.traces_dir,
                case_id=trace.case_id,
                payload_json=trace.payload_json,
            )
            for trace in run.traces
        ]
        count = write_output_csv(
            config.output_path,
            (output_record(result.row) for result in run.results),
        )
    except (OSError, ValueError) as error:
        logger.error("cannot write run artifacts: %s", error)
        return 1

    print(f"wrote {count} rows to {config.output_path}")
    print(f"wrote {len(traces)} traces to {config.traces_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the requested mode and return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    _load_dotenv()

    if args.conversation or args.interactive or args.interpretation is not None:
        data_dir = _data_dir(args, parser)
        configure_logging(args.log_level)
        try:
            store = open_dataset(data_dir)
        except DataLayerError as error:
            print(f"cannot load dataset: {error}", file=sys.stderr)
            return 2
        from orchestrate.nl.service import (
            run_conversation,
            run_interactive,
            run_structured,
        )

        if args.interpretation is not None:
            return run_structured(store, args)
        if args.conversation:
            return run_conversation(store, args)
        return run_interactive(store, args)

    return _run_batch(argv)


if __name__ == "__main__":
    raise SystemExit(main())
