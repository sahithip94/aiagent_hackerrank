# Data retrieval layer (Stage 3)

This package loads the competition dataset exactly once, validates it, and
serves typed, immutable records by ID. It contains no metrics, no budget
allocation, and no LLM calls.

## Pipeline

```text
dataset/
├── marketing_requests.csv ──► csv_source ──┐
├── sample_marketing_requests.csv (optional)┤
├── *.sqlite (8 files) ──► database (schema check) ──► store converters ──┤
├── campaign_briefs/*.md ──► briefs ────────┤
│                                           ├──► repositories (in-memory indexes)
│                                           ├──► integrity checks
└── media/** ──► media (path gate) ─────────┘
                                            │
                                            └──► DatasetStore.load()
                                                   └── bundle(case_id) ──► CaseBundle
```

Example:

```python
from orchestrate.data import DatasetStore

store = DatasetStore.load(r"C:\path\to\dataset")
print(store.integrity.summary())
bundle = store.bundle("case_36")            # scored request
# bundle = store.bundle("case_01", source="sample")  # sample request
```

`DatasetStore.load` raises on missing required files, schema mismatches,
unparsable cells, duplicate primary keys, and `error`-severity integrity
findings. Warnings and info findings are available on `store.integrity`; loading
continues so a later stage can still diagnose the dataset.

## Modules

| Module | Responsibility |
|---|---|
| `errors.py` | Error vocabulary with file/database/table/column/record attributes. |
| `normalize.py` | The only place raw CSV/SQLite values become `str`, `int`, `bool`, `Decimal`, or `date`. |
| `models.py` | Frozen, slotted records mirroring one source row each. |
| `media.py` | Splits and resolves media paths inside `<dataset>/media`; rejects escapes. |
| `database.py` | Read-only SQLite connection (`mode=ro`, `PRAGMA query_only`) and strict schema verification. |
| `indexes.py` | Duplicate-proof primary-key index and order-preserving grouping. |
| `repositories.py` | ID-based lookups; one-to-many groups keep every row. |
| `briefs.py` | Strict Markdown brief parser (six required fields, raw sections preserved). |
| `csv_source.py` | Requests CSV loader with exact header contract. |
| `integrity.py` | Relationship, shape, and media checks; three severities. |
| `store.py` | Eager load orchestration, row conversion, `DatasetStore` API. |
| `bundle.py` | `CaseBundle` assembly by explicit IDs. |

## Guarantees and boundaries

- **Money is always `Decimal`.** SQLite `REAL` values are converted once with
  `Decimal(str(value))`; no `float` leaves the conversion layer.
- **No silent coercion.** A header column that is missing, extra, or reordered
  fails; a cell that cannot be parsed fails with its file/row/column; an
  unexpected SQLite column fails rather than being discarded.
- **Duplicate keys fail.** `IndexedTable` raises `DuplicateRecordError` instead
  of keeping one row. The A/B table uses its real key
  `(comparison_id, arm_id, delivery_id)` and is never collapsed by
  `comparison_id`.
- **History is preserved.** Every ad-limit row and every outcome/secondary
  snapshot is kept. No "latest report" or "current limit" selection happens in
  this layer.
- **Peer data stays visible.** Peer scopes (`case_id IS NULL`, `eligible IS
  NULL`) are indexed as a group, and peer ads are kept under their campaign.
- **Read-only.** Each database is opened with SQLite's read-only URI mode and
  `PRAGMA query_only`, then closed after its table is read. No SQL runs after
  `load()`.
- **Media is a security boundary.** Absolute paths, drive letters, backslashes,
  `..` segments, and symlinks that resolve outside `dataset/media` are rejected.
  A missing file is a warning, not a rewrite.
- **Optional inputs stay optional.** `sample_marketing_requests.csv`,
  `sample_output.csv`, and `output.csv` never block loading the scored file.

## Integrity severities

| Severity | Meaning | Examples |
|---|---|---|
| `error` | Definitive corruption or a broken relationship | delivery → unknown scope/ad, report → unknown delivery, request → missing brief, unsafe media path |
| `warning` | Unusual shape that is still usable | comparison with fewer than two arms, `effective_on` after `reported_on`, missing media file, case with no eligible scope |
| `info` | Observed, expected fact | eligible scope with a $0 cap, media reference count, row counts |

Observed on the official dataset at implementation time: **0 errors**; warnings
for 68 ad-limit rows whose `effective_on` is after `reported_on`; info for 29
eligible scopes with a $0 cap and 240 media references (all files present).

Row counts: 500 requests, 37 sample requests, 1,239 scopes (45 peer), 221 ads,
2,155 deliveries, 4,571 outcome reports, 2,193 secondary reports, 98
comparisons / 210 A/B rows, 594 video segments, 792 ad limits, 30 briefs.

## Data quirks handled explicitly

- `case_scopes.eligible` is `NULL` for peer scopes, distinct from `0`.
- `delivery_report.interactions` is declared nullable but is populated; it is
  kept nullable so a future NULL is not mistaken for a number.
- `ad_limits.max_spend_usd` is declared nullable even though every current row
  has a value; `remaining_capacity` is null on most rows.
- `secondary_limit_pct` in the sample CSV is written as `10.0`; a zero fraction
  is accepted, a true fraction such as `10.5` is rejected.
- A/B `assignment_method`, `changed_element`, and `held_fixed` are per-row
  narratives and legitimately differ between arms; they are stored as tuples of
  distinct observed values, not treated as shared attributes.

## Tests

```powershell
py -m pytest code/tests -q
```

The suite includes fixture datasets for every failure path plus an integration
test against the official dataset when it is present (override with
`ORCHESTRATE_DATA_DIR`). Tests never write to the official dataset.
