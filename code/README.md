# Orchestrate solution

> **Status: foundation only.** The campaign agent and evaluator are not
> implemented. This README will be completed with the final run command,
> evaluator results, and reproducibility details.

## Layout

```text
code/
├── main.py
├── orchestrate/
│   ├── __init__.py
│   ├── agent.py
│   ├── tools.py
│   ├── prompts.py
│   └── utils.py
├── evaluation/
│   ├── __init__.py
│   ├── evaluate.py
│   ├── evaluation.md        # generated from a real scored run
│   └── usage_report.md      # generated from the final full run
├── traces/                  # scored campaign-agent traces
├── tests/
│   └── test_agent.py
├── requirements.txt
├── .env.example
└── README.md
```

The importable modules live in `orchestrate/` because a top-level package named
`code` would shadow Python's standard-library `code` module. `main.py` remains
the required entry point.

## Setup

Python 3.10 or newer is expected. `requirements.txt` is intentionally empty
until real dependencies are chosen.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

On Windows, use `py` instead of `python` if the `python` command resolves to
the Microsoft Store alias.

## Configuration

Copy `.env.example` to a local `.env` and set the external dataset directory.
Do not put a populated `.env` in the submission archive.

```text
ORCHESTRATE_DATA_DIR=C:\path\to\hackerrank-orchestrate-december26\dataset
```

## Planned run

The final command will be added after implementation. The expected shape is:

```powershell
python main.py --data-dir path\to\dataset --output output.csv
```

On Windows, use `py main.py` if `python` is not on PATH.

The run must write one allocation record per scored request without manual CSV
editing.

## Evaluator

`evaluation/evaluate.py` will check evidence retrieval, reasoning, and final
decisions. `evaluation/evaluation.md` and `evaluation/usage_report.md` will be
generated only from the final real run.

## Traces

Scored campaign-agent traces will be written under `traces/` and included in
`code.zip`. Coding-agent session traces are separate and belong in
`chat_transcript.zip`, not in this archive.

## Reproducibility

The completed README will document pinned dependencies, model identifiers,
deterministic settings, caching, costs, and any remaining nondeterminism.
