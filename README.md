# Orchestrate

Unified campaign-planning assistant for the **HackerRank Orchestrate**
December 2026 challenge, *Are the Campaigns Working?* It answers
500 scored marketing requests over 30 client campaigns and can also hold a
natural-language conversation about them.

The project combines a **deterministic decision engine** (data retrieval,
metrics, guardrails, allocation) with an **optional Gemini language layer**
(interpretation, explanation, creative suggestions). Gemini never calculates a
metric, allocates budget or overrides a guardrail.

## Architecture

```text
code/
├── main.py                     unified entry point (batch / conversation / structured)
├── orchestrate/
│   ├── data/                   Stage 3: load, validate, index, CaseBundle
│   ├── metrics/                Stage 4A: objective formulas, statuses, evidence audit
│   ├── allocation/             Stage 4B: ad/scope caps, ranking, funded pairs, skips
│   ├── plan/                   Stage 4C: final row, citations, creative, rationale
│   ├── agent.py                batch orchestration and per-case traces
│   ├── tools.py                read-only facade over the stages
│   ├── utils.py                configuration, CSV/trace writing, logging
│   └── nl/                     natural-language layer
│       ├── discovery.py        campaign / market / reference-case discovery
│       ├── gemini.py           schema-constrained Gemini calls
│       ├── validator.py        independent validation of an interpretation
│       ├── adapter.py          temporary case bundle for explicit restrictions
│       ├── conversation.py     multi-turn state and message routing
│       ├── references.py       human-readable references for internal IDs
│       ├── copywriter.py       grounded creative copy generation
│       ├── explainer.py        fact sheet and explanation validation
│       ├── presenter.py        conversational rendering
│       ├── offline.py          interpretation without a model call
│       └── service.py          orchestration used by main.py
├── evaluation/evaluate.py      independent evaluator of the generated output
├── traces/                     scored agent traces from the final run
└── tests/                      unit, integration, golden and evaluator tests
```

## Request flow

Batch:

```text
marketing_requests.csv
  -> DatasetStore (eager, validated, read-only)
  -> CaseBundle per request
  -> Stage 4A metrics + evidence audit
  -> Stage 4B allocation (caps, guardrails, budget)
  -> Stage 4C final row (citations, creative, comparisons, rationale)
  -> output.csv + one JSON trace per case
```

Conversation:

```text
user text
  -> discovery (brand -> campaign, market -> scope, latest compatible case)
  -> Gemini interpretation (or the offline interpretation)
  -> validator (IDs, locations, budget, objective, event, guardrail)
  -> adapter (temporary bundle with the requested restrictions)
  -> Stage 4A -> 4B -> 4C  (unchanged deterministic engine)
  -> presenter / validated Gemini explanation
  -> conversational answer
```

## Setup

Python 3.10 or newer (developed on 3.14).

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -r code\requirements.txt
Copy-Item .env.example .env
```

Set the dataset directory in `.env` (never commit it):

```text
ORCHESTRATE_DATA_DIR=C:\path\to\hackerrank-orchestrate-december26\dataset
```

On Windows use `py` if `python` is the Microsoft Store alias.

## Gemini configuration

```text
GEMINI_API_KEY=<your key>
GEMINI_MODEL=            # optional; defaults to the constant in orchestrate/nl/gemini.py
```

Without a key the conversation still runs through the deterministic offline
path. No key is ever hardcoded, logged or written to a trace.

## Running

From the repository root:

```powershell
# Batch: all 500 scored requests -> output.csv and traces
py code/main.py --data-dir "C:\path\to\dataset"

# Interactive conversation with Gemini
py code/main.py --conversation --data-dir "C:\path\to\dataset"

# Offline conversation (no model call)
py code/main.py --conversation --offline --data-dir "C:\path\to\dataset"

# Structured interpretation from a JSON file
py code/main.py --interpretation request.json --data-dir "C:\path\to\dataset"

# Single-case free-text harness
py code/main.py --interactive --data-dir "C:\path\to\dataset"
```

Useful flags: `--source sample` (37 worked requests), `--model`,
`--explain`, `--verbose`, `--show-usage`, `--output`, `--traces-dir`.

## Testing

```powershell
$env:ORCHESTRATE_DATASET = "C:\path\to\dataset"
py -m pytest code/tests -q
```

Real-data tests skip cleanly when `ORCHESTRATE_DATASET` is unset. Gemini is
mocked in every automated test; no API request is made.

## Evaluator

```powershell
py code/evaluation/evaluate.py --data-dir "C:\path\to\dataset" --output output.csv
```

It independently re-derives metrics, caps, budget conservation and citations
for every scored case and prints one verdict per case.

## Example conversation

```text
> IKEA has a $500 budget for New York City. Recommend the best placement.
I'd put $120 into IKEA's free anchoring kit ad for New York City. It has the
strongest confirmed cost per outcome at $6.30, and its kit eligibility
rejection rate is 9.09%, within the 12% limit.

$380 of your $500 stays unallocated: New York City's placement is capped at
$120 and that cap is already fully used. A larger budget alone would not help
unless that capacity changes.

> Can you improve the creative?
Suggested ad copy

"Need a replacement wall anchor for an eligible IKEA dresser? Check your
model, then request the free anchoring kit."

Turned the ownership statement into the reader's need.

Performance has not yet been verified.

> Why didn't you choose the other placement?
I chose ad_01 in New York City because it had the strongest confirmed cost per
outcome ($6.30) while its kit eligibility rejection rate passed at 9.09%
against the 12% limit. ad_05 also passed (9.23%) but cost $8.40 per outcome and
the market's $120 cap was already used.
```

## Reproducibility and fallback

- The engine is deterministic: no randomness, clock or network input.
- Gemini output is validated against the records before it is shown; an
  invalid or unavailable response falls back to the deterministic
  explanation and interpretation.
- The batch output is reproducible byte-for-byte from the same dataset.
- Model calls, if enabled, are the only nondeterministic part; they never
  change an allocation, metric or guardrail.

## Submission artifacts

The batch run produces `output.csv`; `code.zip` contains `code/`;
`chat_transcript.zip` contains `log.txt` and the coding-agent trace. See
`AGENTS.md` and `docs/official/` for the official instructions.
