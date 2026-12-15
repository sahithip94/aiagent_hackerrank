# Orchestrate solution

Campaign-planning assistant for the HackerRank Orchestrate December 2026
challenge, *Are the Campaigns Working?* It produces one plan per scored
marketing request and supports a natural-language conversation over the same
deterministic engine.

Gemini is used only for language: interpreting a request into a validated JSON
shape and explaining an already-decided result. It never calculates a metric,
allocates budget or overrides a guardrail. Without a key the project still runs
(batch, structured input, and conversation through the offline path).

## Prerequisites

- Python 3.10+ (developed on 3.14).
- The December kickoff dataset directory, kept outside this solution and opened
  read-only.
- `google-genai` and `python-dotenv` (see `requirements.txt`); the deterministic
  engine itself uses only the standard library.

## Setup

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -r code\requirements.txt
Copy-Item .env.example .env
```

Set `ORCHESTRATE_DATA_DIR`, and optionally `GEMINI_API_KEY` / `GEMINI_MODEL`,
in `.env` (never commit it) or pass `--data-dir` on the command line.

## Commands

Run from the repository root:

```powershell
# Batch: 500 scored requests -> output.csv + traces
py code/main.py --data-dir "C:\path\to\dataset"

# Sample batch (37 worked requests)
py code/main.py --data-dir "C:\path\to\dataset" --source sample --output outputs\sample_output.csv

# Conversation with Gemini
py code/main.py --conversation --data-dir "C:\path\to\dataset"

# Conversation without any model call
py code/main.py --conversation --offline --data-dir "C:\path\to\dataset"

# Structured interpretation
py code/main.py --interpretation request.json --data-dir "C:\path\to\dataset"

# Evaluator
py code/evaluation/evaluate.py --data-dir "C:\path\to\dataset" --output output.csv

# Tests
$env:ORCHESTRATE_DATASET = "C:\path\to\dataset"
py -m pytest code/tests -q
```

From an extracted `code.zip` (the archive root is the contents of `code/`),
use `py main.py ...` with the same flags.

## Architecture

| Package | Responsibility |
| --- | --- |
| `orchestrate.data` | Stage 3: eager load, integrity checks, indexes, `CaseBundle`. |
| `orchestrate.metrics` | Stage 4A: objective formulas, statuses, snapshot audit. |
| `orchestrate.allocation` | Stage 4B: ad and scope caps, ranking, funded pairs, skip reasons. |
| `orchestrate.plan` | Stage 4C: final row, citations, creative, comparisons, rationale. |
| `orchestrate.nl` | Natural-language layer: discovery, Gemini, validation, adaptation, conversation, references, copywriting, explanation and presentation. |
| `orchestrate.agent` | Batch orchestration and per-case traces. |
| `orchestrate.utils` | Configuration, CSV/trace writing, logging. |
| `evaluation.evaluate` | Independent evaluator. |

Money is always `Decimal`. The dataset is never copied into the solution.

## How comparisons are used

Stage 4A qualifies each A/B group (owned by the case, at cutoff, client-only,
settled arms) without selecting a winner. Stage 4C reports analyzed findings
with per-arm numbers, and proposes one test when the request asks for it. The
allocation never uses A/B results.

## How the evaluator reviews decisions

`evaluation/evaluate.py` re-implements candidate selection, snapshot selection,
metric arithmetic, caps, budget conservation and guardrail checks from the raw
records (it never calls the decision code). Each case gets a verdict with the
relevant steps marked `official` or `additional`.

## Reproducibility

The deterministic engine has no randomness, clock or network input, and the
batch output is reproducible byte-for-byte. Gemini responses are validated
against the records; invalid or unavailable responses fall back to the
deterministic path. Model calls, when enabled, are the only nondeterministic
part and never change an allocation.
