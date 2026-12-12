# Orchestrate

Development checkout for the **HackerRank Orchestrate AI Agent Hackathon**
(December 2026).

> **Status: foundation only.** The campaign agent and evaluator are not
> implemented. No dependencies are installed, no scored run has been executed,
> and no `output.csv` exists yet.

## Source of truth

| Item | Location |
|---|---|
| Official repository (read-only) | `C:\Users\Lenovo\OneDrive\Desktop\hackerrank-orchestrate-december26` |
| Snapshot commit | `44cc3a7` on `main` |
| Development checkout | `C:\Users\Lenovo\OneDrive\Desktop\orchestrate` |
| External dataset | `C:\Users\Lenovo\OneDrive\Desktop\hackerrank-orchestrate-december26\dataset` |

The official repository is never modified. Its `AGENTS.md` is copied verbatim
to this root, and the other instruction documents are snapshotted under
`docs/official/`. See `docs/official/SOURCE.md` for provenance and hashes.

The dataset is **not copied** into this checkout. It is supplied through
configuration and opened read-only.

## Layout

```text
orchestrate/
├── AGENTS.md                     # verbatim official instructions
├── log.txt                       # append-only development transcript (ignored)
├── code/                         # exact root of code.zip
│   ├── main.py                   # entry point placeholder
│   ├── orchestrate/
│   │   ├── __init__.py
│   │   ├── agent.py
│   │   ├── tools.py
│   │   ├── prompts.py
│   │   └── utils.py
│   ├── evaluation/
│   │   ├── __init__.py
│   │   └── evaluate.py           # evaluator placeholder
│   ├── traces/                   # scored agent traces (ignored contents)
│   ├── tests/
│   │   └── test_agent.py
│   ├── requirements.txt          # empty until real dependencies are chosen
│   ├── .env.example
│   └── README.md                 # solution README shipped in code.zip
├── data/                         # empty; dataset stays external
│   └── .gitkeep
├── outputs/                      # scratch and validation artifacts
│   └── .gitkeep
├── logs/                         # development-time logs
│   └── .gitkeep
├── docs/
│   ├── official/                 # official instruction snapshots
│   └── dataset-notes.md          # schemas and contracts, to be added
├── agent-trace/                  # OpenCode exports (ignored)
│   └── opencode/
├── submission-stage/             # clean packaging area (ignored)
├── .env                          # local values only (ignored)
├── .env.example
├── .gitignore
└── README.md
```

`.git/` is intentionally omitted from the tree above.

The importable modules live in `code/orchestrate/` because a top-level package
literally named `code` shadows Python's standard-library `code` module. The
required official entry point remains `code/main.py`.

## Submission artifact mapping

| Artifact | Development location | Upload destination |
|---|---|---|
| Solution code | `code/` | Root of `code.zip` |
| Generated plans | `output.csv` at the development root | `output.csv` |
| Development transcript | `log.txt` | Root of `chat_transcript.zip` |
| Coding-agent traces | `agent-trace/` | `agent-trace.zip` inside `chat_transcript.zip` |
| Scored campaign-agent traces | `code/traces/` | Inside `code.zip` |
| Evaluator reports | `code/evaluation/` | `evaluation/` inside `code.zip` |

## Module responsibilities

| Path | Purpose |
|---|---|
| `code/main.py` | Application entry point and future CLI. Currently prints a status message only. |
| `code/orchestrate/agent.py` | Future campaign planning orchestration. Placeholder only. |
| `code/orchestrate/tools.py` | Future read-only retrieval and inspection tools. Placeholder only. |
| `code/orchestrate/prompts.py` | Future system prompts and templates. Placeholder only. |
| `code/orchestrate/utils.py` | Future configuration, structured I/O, validation, logging, and trace helpers. |
| `code/evaluation/evaluate.py` | Future evidence, reasoning, and decision evaluator. Placeholder only. |
| `code/traces/` | Scored runtime traces from the final 500-case run. |
| `code/tests/` | Unit and integration tests for the solution. |
| `docs/official/` | Read-only snapshots of the official instructions. |
| `log.txt` | Human-readable append-only development transcript. |
| `agent-trace/` | Coding-agent session exports for the transcript archive. |

## Setup

Python 3.10 or newer is expected. Dependencies are intentionally empty for now.

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install --upgrade pip
```

On this Windows machine, `python` currently resolves to the Microsoft Store
alias, so the commands use the `py` launcher. After activation, `python` points
to the virtual environment.

Do not install solution dependencies until they are chosen and added to
`code/requirements.txt`.

## Configuration

Copy the template and set the external dataset path locally:

```powershell
Copy-Item .env.example .env
```

Then set:

```text
ORCHESTRATE_DATA_DIR=C:\path\to\hackerrank-orchestrate-december26\dataset
```

`.env` is ignored by Git. The solution must read the path from configuration or
a CLI argument; it must not hardcode the machine-specific dataset path.

## Running

The current entry point only reports that the foundation is ready:

```powershell
py code/main.py
```

The final scored run command will be documented in `code/README.md` after the
campaign agent is implemented.

## Testing

The placeholder smoke tests can be run with pytest when available:

```powershell
py -m pytest code/tests
```

Tests must eventually cover normal cases, edge cases, and adversarial inputs.

## Development transcript and traces

- `log.txt` follows the official per-turn format and is append-only.
- The current OpenCode session will be exported after it closes and staged under
  `agent-trace/opencode/` for `chat_transcript.zip`.
- Scored campaign-agent traces will be written to `code/traces/` during the
  final run and included in `code.zip`.

Chat transcripts, evaluation verdicts, usage figures, and traces must come from
real activity. They are never fabricated or hand-edited.

## Git policy

The initial baseline commit contains the tracked foundation. The following are
ignored by design: `.env`, `log.txt`, `output.csv`, `code.zip`,
`chat_transcript.zip`, `agent-trace.zip`, `agent-trace/`, `submission-stage/`,
generated evaluation reports, scored traces, virtual environments, caches, and
local dataset copies.

## Next steps

1. Inspect the dataset schemas read-only and document them.
2. Define the input/output contract and validation rules.
3. Implement read-only retrieval tools and test them on the sample requests.
4. Implement the campaign agent and evaluator.
5. Run the full 500-case evaluation, generate real reports and traces, then
   package and verify the submission.

No campaign agent implementation starts until explicitly requested.
