# Dataset notes — Stage 2 investigation

**Status:** complete, read-only investigation. No dataset file was modified, moved, or copied.
**Source:** `C:\Users\Lenovo\OneDrive\Desktop\hackerrank-orchestrate-december26\dataset` (official repository checkout, left untouched).
**Method:** CSV profiling with pandas, SQLite profiling with the standard `sqlite3` module opened in read-only URI mode (`mode=ro`), page-by-page reading of all 30 campaign briefs, filesystem walk of `media/`, and a full dump of the 37 sample requests plus their worked answers in `sample_output.csv`.
**Date of investigation:** 2026-12-12.

This document is written to be readable by someone who has never seen the challenge. Each section starts with the plain-language idea and then gives the exact numbers. All numbers below were measured, not estimated. Where something could not be determined, it is listed in **§14 Uncertainties**.

---

## 1. The one-paragraph version

The dataset is a synthetic but internally consistent advertising-planning world. Thirty client campaigns (IKEA, Starbucks, Target, …) each have a brief with a budget and a testing allowance. For every scored request, the planner is given a **question**, an **as-of cutoff**, a **decision deadline**, a **remaining budget**, a **primary objective**, a **qualifying success event**, and a **secondary guardrail metric with a limit**. The evidence lives in eight SQLite tables: which audience/placement combinations ("scopes") are eligible and capped, which creative variants ("ads") exist, what each ad actually delivered and spent, how many qualifying outcomes it produced, what the secondary metric looked like, plus A/B comparisons, video-segment retention, and per-ad spend limits. The 37 sample requests come with human-written worked answers, which reveal the expected reasoning style and the exact output JSON shape.

The whole exercise is therefore a **grounded decision task**: choose which (ad, scope) pairs to fund, split the budget, respect caps and the secondary limit, ignore evidence that is not yet settled at the cutoff, and cite the specific records used.

---

## 2. File inventory

131 files, 26.3 MB.

| Kind | Count | Notes |
|---|---:|---|
| `.sqlite` databases | 8 | one table each, ~10–4.5k rows |
| `.csv` files | 4 | requests, sample requests, sample answers, empty answer template |
| `.md` files | 31 | 30 campaign briefs + 1 `output_json.md` contract |
| `.jpg` images | 60 | static ad creative |
| `.mp4` videos | 28 | video ad creative |
| **Total** | **131** | |

```
dataset/
  marketing_requests.csv          500 scored requests
  sample_marketing_requests.csv    37 worked-example requests
  sample_output.csv                37 worked answers
  output.csv                       header only (the file we must fill)
  output_json.md                   JSON field contract
  ads.sqlite  case_scopes.sqlite  delivery_report.sqlite
  outcome_reports.sqlite  secondary_reports.sqlite
  ab_tests.sqlite  video_segment_metrics.sqlite  ad_limits.sqlite
  campaign_briefs/                 30 briefs, one per campaign
  media/<brand>/…                  88 creative files
```

`output.csv` is 147 bytes and contains only the header. It is the template for our generated answer.

---

## 3. Mental model: six layers

Think of the data as six layers, each one explaining the previous:

1. **Offer layer — campaign brief.** What the client sells, the primary metric, the qualifying outcome definition, total budget, testing allowance, and deadline rule.
2. **Request layer — `marketing_requests.csv`.** One concrete decision: "you have $X left, decide by date D, using only evidence visible on date A."
3. **Eligibility layer — `case_scopes.sqlite`.** For that request, which country/region/audience/platform/channel combinations may be booked, with an eligibility flag and a spend cap.
4. **Creative layer — `ads.sqlite` (+ `media/`).** Which ad variants exist for the campaign (and which competitor/"peer" ads exist for contrast), their copy, CTA, and media file.
5. **Performance layer — `delivery_report`, `outcome_reports`, `secondary_reports`, `video_segment_metrics`, `ab_tests`, `ad_limits`.** What each ad × scope delivery actually did: impressions, clicks, spend, funnel events, qualifying outcomes, guardrail rates, segment retention, controlled comparisons, and explicit spend limits.
6. **Answer layer — `sample_output.csv`.** The worked answers: allocation JSON, unallocated budget, per-candidate metrics, creative recommendation, comparison(s), evidence citations, and a plain-English rationale.

The central join is:

```
request.case_id
   └─ case_scopes.case_id = request.case_id
        └─ delivery_report.scope_id = case_scopes.scope_id
             ├─ delivery_report.ad_id = ads.ad_id
             ├─ outcome_reports.delivery_id = delivery_report.delivery_id
             ├─ secondary_reports.delivery_id = delivery_report.delivery_id
             ├─ ab_tests.delivery_id = delivery_report.delivery_id
             ├─ video_segment_metrics.delivery_id = delivery_report.delivery_id
             └─ ad_limits.(scope_id, ad_id) = (case_scopes.scope_id, ads.ad_id)
```

No SQLite file declares a foreign key. All relationships are **implicit by ID string**, so a join that silently matches nothing will not raise an error. Always check row counts after a join.

---

## 4. The four CSV files

### 4.1 `marketing_requests.csv` — 500 rows × 13 columns

These are the scored requests. One row = one decision to make and answer.

| Column | Type | Meaning / observed values |
|---|---|---|
| `case_id` | text | `case_36` … `case_643`; 500 distinct IDs out of 608 possible in that range (108 unused). Zero-padded, not contiguous — compare as text, don't assume arithmetic. |
| `campaign_id` | text | `campaign_01` … `campaign_30`, 30 distinct. 16–20 requests per campaign. |
| `question` | text | The natural-language brief for this decision. 329 unique wordings; 171 rows repeat an earlier question (mostly within the same campaign). |
| `as_of` | date text | Evidence cutoff, `2026-01-13` … `2026-12-20`. Reports dated after this must not be used. |
| `decision_deadline` | date text | 2, 3, or 4 days after `as_of` (98 / 290 / 112 rows). |
| `budget_usd` | integer | Remaining budget for this decision, `$120`–`$215`. **Per decision, not per campaign.** |
| `objective` | text | `cost_per_outcome` (418), `net_value` (52), `max_confirmed_outcomes` (30). |
| `success_event` | text | The qualifying event name that must be counted, e.g. `first_fulfilled_attributed_app_order`. One per campaign, so these are campaign-level definitions. |
| `outcome_value_usd` | float, mostly null | Only set for some `net_value` cases (36/52): `$26` or `$42` per retained order. |
| `incentive_cost_usd` | float, mostly null | 10 rows, all `net_value`: unit cost of the incentive ($0.55–$3.00). `outcome_value_usd` and `incentive_cost_usd` are never both set in the same row. |
| `secondary_metric` | text | Guardrail metric name; 33 distinct across the 500 rows. |
| `secondary_operator` | text | `<=` (490) or `>=` (10). Floors and ceilings both occur. |
| `secondary_limit_pct` | integer | Limit in percent (e.g. `10` = 10%). |

Important interpretation notes:

- **`budget_usd` is a slice, not the brief budget.** Example: campaign_07's brief total is $460, but its 16 requests carry budgets summing to $2,514 and a single request can be $207. Treat the request budget as the amount this decision may commit.
- `objective` decides what "best" means:
  - `cost_per_outcome` → minimize spend ÷ qualifying outcomes.
  - `net_value` → maximize retained-order contribution minus ad spend (needs `outcome_value_usd` / `incentive_cost_usd` and the retained count).
  - `max_confirmed_outcomes` → maximize the count of confirmed outcomes within the budget.
- `success_event` is the only count that should be credited. Funnel events (installs, order starts, bookings) are context, never the result.

### 4.2 `sample_marketing_requests.csv` — 37 rows × 13 columns

Same schema as the full file. Covers all 30 campaigns: 25 campaigns have 1 sample case; campaign_03 and campaign_30 have 3 each; campaign_17, campaign_19, and campaign_22 have 2 each. Case IDs are `case_01`–`case_35` plus `case_636` and `case_637`. Budgets range from **$0** to **$200** (deliberately includes impossible and tiny budgets). Objectives: 34 `cost_per_outcome`, 2 `net_value`, 1 `max_confirmed_outcomes`.

### 4.3 `sample_output.csv` — 37 rows × 8 columns

The worked answers. Same header as the empty `output.csv`:

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,
creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

| Column | Shape |
|---|---|
| `allocations_json` | array of `{ad_variant_id, scope:{scope_id}, allocation_usd}` |
| `unallocated_budget_usd` | number; `budget = sum(allocations) + unallocated` holds in all 37 rows (verified) |
| `decision_metrics_json` | array of `{ad_variant_id, scope:{scope_id}, primary:{name,value,unit,status}, secondary:{name,value,unit,status,operator,limit,meets_limit}}`; 270 entries in total |
| `creative_recommendations_json` | array of `{ad_variant_id, element, proposed_change, reason?, reference?, source_id?}` |
| `comparisons_json` | array of `{comparison_id, status, arms, varied, held_fixed, finding?, decision_rule?, estimated_cost_usd?, available_for_test_usd?, fits_budget?}` |
| `evidence_refs_json` | array of `{source_id, detail}`; 752 entries, 8–27 per case |
| `rationale` | 1–3 sentences of plain English |

Verified properties of the worked answers:

- Allocations never exceed the scope's `max_spend_usd` and never exceed an `ad_limits.max_spend_usd` when one exists.
- `unallocated_budget_usd` absorbs everything not committed: values 0–200. Two cases leave the whole budget unallocated (`case_13`, `case_34`).
- Zero-allocation decisions are legitimate answers (hold the spend).
- Allocation counts: 0 → 2 cases, 1 → 13, 2 → 20, 3 → 2. So most decisions fund two (ad, scope) pairs.
- Metric `status` is always `confirmed` for the primary in the samples (270/270). Secondary: 206 `confirmed`, 64 `pending`. A pending secondary is allowed and is the point of several questions.
- Evidence source IDs use these prefixes: `case_…`, `scope_…`, `ad_…`, `delivery_…`, `outcome-report_…` (269 refs), `secondary-report_…` (270), `ad-limit_…` (10), `video-segment_…` (4), `ab-test_…` (2). Note the prefix names do **not** match the table names exactly.

### 4.4 `output.csv`

Header-only template, identical columns to `sample_output.csv`. This is what our solution must regenerate for the 500 scored requests.

---

## 5. The eight databases

All are SQLite 3, one table each, legacy journal mode, no declared foreign keys. Numbers below are exact row counts.

### 5.1 `case_scopes.sqlite` → `case_scopes` (1,239 rows)

The eligibility book. One row = one bookable (or deliberately non-bookable) audience placement.

| Column | Meaning |
|---|---|
| `scope_id` | Primary key, `scope_01`-style. |
| `case_id` | Owning request; **NULL for the 45 "peer" scopes** (see §6.3). |
| `country`, `region` | Geography, e.g. `US` / `Seattle`. Regions are a mix of cities, states, and media regions ("US Eastern", "West Coast"). |
| `audience` | Human description, e.g. `new eligible iPhone customers`, `eligible dresser owners`. Occasionally contains editorial text like `Unbooked reserve audience, excluded from this placement` or a language note. |
| `platform`, `channel` | e.g. `Facebook` / `facebook_feed`, `Instagram` / `instagram_reels`. |
| `device`, `os`, `language`, `age_band` | Targeting detail; frequently NULL. |
| `eligible` | 1 = may be booked, 0 = may not. |
| `max_spend_usd` | Placement spend cap in dollars; NULL when not applicable. |

Observed structure:

- 1,194 case scopes + 45 peer scopes.
- 468 ineligible / 726 eligible. **Every scored case has at least one eligible scope** (checked: min eligible count per case = 1).
- Caps: 646 eligible rows have a numeric cap, 80 eligible rows have `max_spend_usd = NULL`, **29 eligible rows have a cap of exactly $0** (eligible but unfundable today — a common trap), 468 ineligible rows all have NULL caps.
- Numeric caps range $0–$160 across 58 distinct values, heavily clustered at $120–$160. 47 cases have **no numeric cap on any** of their scopes (80 eligible rows total) — for those, only the request budget and `ad_limits` constrain spend.
- 3 scopes have no deliveries; all three are ineligible reserve/prospecting audiences. So "no delivery data" is never evidence of performance.

### 5.2 `ads.sqlite` → `ads` (221 rows)

The creative catalogue.

| Column | Meaning |
|---|---|
| `ad_id` | Primary key. Globally unique in this dataset: 221 rows, 221 distinct IDs. The declared `UNIQUE (campaign_id, ad_id)` is therefore redundant but harmless. |
| `campaign_id` | Owning campaign. |
| `ad_copy` | Headline/body text; may be NULL (image- or video-only creative). |
| `cta` | Call to action text. |
| `media_path` | One or more file paths, **newline-separated**, relative to the dataset root. Empty string = text-only ad. |
| `ad_source` | `campaign` (client creative, 207 rows) or `peer` (competitor creative, 14 rows). |
| `brand` | Brand name, e.g. `Starbucks`, `Dunkin’`, `Flipkart`, `Meesho`. |

Peer ads are deliberately confounded comparisons: each peer brand is a plausible competitor of that campaign's client (Best Buy vs Target, Dunkin' vs Starbucks, Lindt vs Cadbury, Google Pixel vs Samsung, Ford Pro UK vs Renault, Meesho vs Flipkart, New Balance vs Nike, Gong cha Vietnam vs CHAGEE, Square vs Stripe, Anker soundcore vs JBL). Their copy bundles several offers at once, which is exactly why it can't be used as a clean benchmark.

The catalogue splits by who used it:

| Ads | Used by |
|---|---:|
| 84 | both full-request and sample-case deliveries |
| 79 | full-request deliveries only (mostly the `ad_141`–`ad_221` block of language/model-check variants) |
| 44 | sample-case deliveries only |
| 14 | peer scopes only |

Every ad is delivered at least once; there are no unused catalogue entries. The `ad_141`–`ad_221` block is campaign creative with local-language copies (Marathi, Telugu, Spanish) or stricter "check your model/eligibility first" wording. Because those variants appear only in the 500 scored cases, any solution tuned by hand to the sample ads will miss them.

### 5.3 `delivery_report.sqlite` → `delivery_report` (2,155 rows)

One row = one ad shown against one scope on one date.

| Column | Meaning |
|---|---|
| `delivery_id` | Primary key. |
| `scope_id` | Where it ran. |
| `delivery_date` | 2025-02-18 … 2026-12-09. |
| `impressions`, `clicks`, `interactions` | Top-of-funnel counts. `interactions` is never NULL and is always ≥ `clicks`; the dataset's own definitions describe it as clicks plus reactions/saves. |
| `video_starts` | Non-null **only for video ads** (903 of 903 video deliveries); always NULL for image and text ads (1,150 + 102). |
| `spend_usd` | Money spent on that delivery; total across the table $1,113,375.40. |
| `ad_id` | Which creative ran. |

Coverage: 1,236 of the 1,239 scopes have deliveries (1–5 each). 526 deliveries belong to peer ads, all attached to peer scopes.

### 5.4 `outcome_reports.sqlite` → `outcome_reports` (4,571 rows)

The result ledger. Two `stage` values:

- `funnel` (2,289 rows): intermediate steps — `attributed_new_install`, `kit_request_started`, `demo_booked`, `featured_units_ordered`, etc. 41 distinct events. These are **never** the qualifying outcome.
- `outcome` (2,282 rows): the qualifying events. 41 distinct names: the 30 client `success_event` definitions plus 11 peer-brand outcomes (e.g. `retained_aeroclip_order`, `qualified_e_transit_enquiry`).

| Column | Meaning |
|---|---|
| `report_id` | Primary key. |
| `delivery_id` | Which delivery the report covers. |
| `event` | Event name. |
| `stage` | `funnel` or `outcome`. |
| `count` | Number of events; **NULL = not settled yet**. 62 such rows. |
| `reported_on` | When the report became visible. Compare to `as_of`. |
| `settles_on` | Present **only** on pending rows; the date the number is expected. |
| `measurement_definition` | Free text, present on 522 rows. Highly informative about data quality. |

Why `measurement_definition` matters — real examples found in the table:

- `"Signed review replacing the cumulative snapshot. Exclusions include …"` → trustworthy, use it.
- `"Planning deck labels this result as ad_97 across two delivery records. This is a planning attribution. Confirm the served creative…"` → an aggregate marketing claim that happens to be attached to a delivery; **not** defensible per-delivery evidence.
- `"Dashboard placeholder. The signed qualifying outcome report controls the decision."` → explicitly do not use.
- `"Operational dashboard export. Rolling 14-day request submissions at refresh time. Includes repeated household submissions and pending model checks."` → inflated/duplicated counts.
- `"Engaged sessions. The final day is a partial export."` → partial-window denominator.
- `"Signed return reconciliation. Seven of the 90 originally credited orders were returned…"` → a restated, lower count.

Snapshot history: most (delivery, event) pairs have 1 report; 165 have 2 and 2 have 3. So the *same* delivery can have an early and a later, different count. Always take the latest report at or before `as_of`.

### 5.5 `secondary_reports.sqlite` → `secondary_reports` (2,193 rows)

The guardrail metric ledger. 61 distinct metrics; window is 3 days for 1,660 rows, 7 days for 502, and 2/4/5/6/8 days rarely.

| Column | Meaning |
|---|---|
| `report_id` | Primary key. |
| `delivery_id` | Which delivery. |
| `metric` | e.g. `seven_day_uninstall_rate`, `kit_request_rejection_rate`, `late_gift_fulfillment_rate`. |
| `numerator`, `denominator` | The raw counts. Rate = numerator / denominator × 100. |
| `window_days` | Measurement window. |
| `reported_on`, `settles_on` | As above; `settles_on` only on pending rows. |
| CHECK constraints | numerator ∈ [0, denominator]; pending = numerator IS NULL AND settles_on present. |

77 rows are pending (numerator NULL). Coverage: 2,096 of 2,155 deliveries. Denominators are the reviewed cohort sizes, and they differ per delivery — that's why "one more failure" stress tests are computable.

### 5.6 `ab_tests.sqlite` → `ab_tests` (210 rows, 98 comparisons)

Controlled comparisons. Each `comparison_id` has exactly **2 distinct arms**, but 14 comparisons have 3 rows: one arm is linked to two delivery records. So 84 × 2 + 14 × 3 = 210.

| Column | Meaning |
|---|---|
| `comparison_id` | Groups rows into one test (`ab-test_01`…). |
| `arm_id` | Arm label. |
| `delivery_id` | The delivery that arm corresponds to. |
| `assignment_method` | How traffic was split. |
| `changed_element` | What differed (e.g. "video attached versus text only", "opening scene"). |
| `held_fixed` | Comma-separated list of what did **not** change. |
| `reported_on` | When results became visible. |

Every campaign has at least one comparison (4–12 rows). A comparison is only usable if its `reported_on` ≤ `as_of`; otherwise it is a *proposed* test, not evidence.

### 5.7 `video_segment_metrics.sqlite` → `video_segment_metrics` (594 rows, 270 deliveries)

Segment-level retention for video ads.

| Column | Meaning |
|---|---|
| `segment_report_id` | Primary key. |
| `delivery_id` | Video delivery. |
| `segment_start_ms`, `segment_end_ms` | Segment boundaries in milliseconds. |
| `playbacks_at_start`, `playbacks_at_end` | Viewers entering/leaving the segment; `playbacks_at_end ≤ playbacks_at_start`. |
| `cta_clicks` | CTA clicks attributable to that segment. |
| `reported_on` | Visibility date. |

270 deliveries have segment data (2 segments → 222 deliveries, 3 → 42, 4 → 6). 75 of the 92 video ads have segment data; 17 video ads have none. **No non-video ad ever has segment data.**

Derived metric used in the worked answers: CTA clicks per 100 playbacks at a segment = `cta_clicks / playbacks_at_start × 100`.

### 5.8 `ad_limits.sqlite` → `ad_limits` (792 rows)

Explicit, ad-specific restrictions that override or tighten scope caps.

| Column | Meaning |
|---|---|
| `limit_id` | Primary key. |
| `scope_id`, `ad_id` | The exact pair the limit applies to. |
| `max_spend_usd` | Hard ad-level spend cap (all 792 rows have one). |
| `remaining_capacity` | Integer units of remaining stock/capacity; non-null on only 18 rows. |
| `effective_on`, `reported_on` | Validity and visibility dates. |
| `reason` | Free text explaining the limit (263 distinct strings). |

Examples of reasons: "Boston operations cleared up to $55 of additional spend for this placement and variant", "Updated operations approval for participating store pickup slots…", "Inventory confirmed a caption-only placement".

Two different constraint types exist here and must not be confused: a dollar cap (`max_spend_usd`) and a physical capacity (`remaining_capacity`, mostly 0 = nothing left). Some limits are per-(scope, ad); a scope cap in `case_scopes` still applies on top.

---

## 6. Linkages, coverage, and the traps hidden in the joins

### 6.1 Case → scope coverage

- All 500 full-request case IDs have scopes; no request is orphaned.
- 537 distinct case IDs appear in `case_scopes` (500 full + 37 sample).
- Scopes per case: 1 → 50 cases, 2 → 356, 3 → 92, 4 → 39.
- Every case has ≥ 1 eligible scope, and ≤ 3 eligible scopes.

### 6.2 Delivery → report coverage

Deliveries partition cleanly by whose scope they sit on:

| Owner | Deliveries |
|---|---:|
| the 500 scored requests | 1,584 |
| the 37 sample cases | 526 |
| peer scopes (`case_id` NULL) | 45 |
| **total** | **2,155** |

Within the scored set, every ad's `campaign_id` matches the case's campaign (0 mismatches). The 526 "mismatches" you see if you join only against `marketing_requests.csv` are simply the sample cases, which live in `sample_marketing_requests.csv` instead.

| Table | Coverage |
|---|---|
| `delivery_report` | 2,155 rows / 1,236 scopes |
| `outcome_reports` | 2,155 of 2,155 deliveries (funnel and/or outcome) |
| `secondary_reports` | 2,096 deliveries |
| `video_segment_metrics` | 270 deliveries |
| `ab_tests` | 210 delivery-arm rows, 98 comparisons |
| `ad_limits` | 792 (scope, ad) pairs |

### 6.3 The 45 peer scopes and 14 peer ads

`case_scopes.case_id` is NULL for 45 scopes. These are competitors' placements. They have their own deliveries (45), all with `ad_source = 'peer'`. Their audience strings often differ from the client's, but sometimes overlap exactly. Example from `case_33`: peer scope_273 `IN/Hyderabad · eligible first-time app shoppers · Facebook/facebook_feed` is byte-identical in region/audience/platform to client scope_124. That is the designed trap: the peer ran in the same slot, but its creative bundles several incentives, so its performance is not a fair benchmark.

Peer ads are stored under the client's own `campaign_id` (Dunkin' `ad_17` sits in `campaign_03` alongside Starbucks), so filtering by campaign does **not** separate them — filter on `ad_source`. Peer deliveries also carry much larger spend ($300–$1,500) and impressions (30k–300k) than client deliveries, so including them silently distorts any cost-per-outcome average. The safe pattern is: join client scopes via `case_id`, then require `ads.ad_source = 'campaign'`.

### 6.4 Report timing vs `as_of`

64 of the 500 scored cases have at least one report (outcome or secondary) dated **after** their `as_of`. That is ~13% of requests where reading the newest row blindly produces a different (and wrong) answer. Pending rows with `settles_on` after `as_of` are the same trap in explicit form: the question often names the future date and asks whether it lands before the decision deadline.

### 6.5 Budget arithmetic

- `budget_usd` is per request and does not reconcile with brief totals in any additive way: within each campaign, the sum of its 16–20 request budgets is 3–6× the brief total.
- Allocations in the worked answers always satisfy `sum(allocations) + unallocated = budget`.
- Caps bind at two levels: scope cap (`case_scopes.max_spend_usd`) and ad-level cap (`ad_limits.max_spend_usd`). The worked answers respect both. 29 eligible scopes have a $0 cap, which forces $0 allocation even though the placement is "eligible".

---

## 7. Campaign briefs (30 files)

`campaign_briefs/<brand>.md`, one per campaign, all with the same skeleton:

```markdown
# <Brand> · <campaign tagline>
- **Campaign ID** `campaign_NN`
## What the campaign is about
<one paragraph: product, geography, goal>
## Success criteria
- **Primary metric** <what to optimize, sometimes with counting/exclusion rules>
- **Qualifying outcome** <precise definition, including attribution windows>
## Budget
- **Total budget** USD <n>.
- **Testing allowance** Up to USD <n> of the total.
- **Decision deadline** <2–4 days / before a named cutoff>
```

Campaign map (client brand, peer brand where present, brief total / testing allowance):

| Campaign | Client | Peer | Brief total | Testing allowance |
|---|---|---|---:|---:|
| 01 | IKEA | — | 600 | 300 |
| 02 | Target | Best Buy | 650 | 320 |
| 03 | Starbucks | Dunkin' | 580 | 280 |
| 04 | Cadbury | Lindt | 640 | 320 |
| 05 | Postman | — | 560 | 280 |
| 06 | AT&T | — | 700 | 350 |
| 07 | DailyObjects | — | 460 | 230 |
| 08 | Apple | — | 780 | 390 |
| 09 | Samsung | Google Pixel | 620 | 310 |
| 10 | NVIDIA | — | 800 | 400 |
| 11 | Barnes & Noble | — | 440 | 220 |
| 12 | Ramp | — | 770 | 380 |
| 13 | Fanout | — | 560 | 280 |
| 14 | DraftKings | — | 600 | 300 |
| 15 | Red Bull | — | 720 | 360 |
| 16 | Amul | — | 450 | 220 |
| 17 | Renault | Ford Pro UK | 810 | 420 |
| 18 | Amazon | — | 640 | 320 |
| 19 | Flipkart | Meesho | 670 | 330 |
| 20 | Nike | New Balance | 540 | 270 |
| 21 | PUMA | — | 740 | 370 |
| 22 | CHAGEE | Gong cha Vietnam | 480 | 240 |
| 23 | Stripe | Square | 620 | 310 |
| 24 | Lovable | — | 600 | 300 |
| 25 | JBL | Anker soundcore | 570 | 280 |
| 26 | Bose | — | 690 | 340 |
| 27 | Hershey's | — | 620 | 310 |
| 28 | LinkedIn | — | 510 | 250 |
| 29 | Cursor | — | 660 | 330 |
| 30 | GitHub | — | 530 | 260 |

Notable brief-level rules that change how numbers are counted:

- **Starbucks:** first paid in-app order within 48 h of an install that happened within 24 h of the click; fulfilled at a participating store; canceled/refunded/duplicate orders excluded.
- **Barnes & Noble:** net contribution after returns and ad spend — so the metric is money, not a rate.
- **Target:** individual featured Apple units, canceled/returned units deducted — so counts are unit-level, not order-level.
- **GitHub:** one *first verified workflow* after an attributed new install, verified against an expected output. Verification failure is the guardrail.
- **Testing allowance is a carve-out of the total budget** (about half, rounded to the nearest $10), and several sample questions ask whether a proposed two-arm test at a stated per-arm cost fits in the money left over.

---

## 8. Media

- `media/` contains 88 files in 39 brand folders (some folders hold 1 file, most hold 2, a few hold more).
- 60 `.jpg` (static) + 28 `.mp4` (video).
- `ads.media_path` holds dataset-relative POSIX paths, newline-separated. There are **240 path entries across 213 non-empty ads**, resolving to **88 distinct files**.
- Coverage checks: **0 referenced files missing on disk; 0 media files unreferenced.** The media set is exactly the union of what the ads point at.
- 8 ads have an empty `media_path` → text-only creative (no image, no video). All their deliveries have NULL `video_starts`.
- 6 ads reference multiple files:
  - campaign_07 (`DailyObjects`): `ad_33`, `ad_36`, `ad_153` each point at 8 files (a carousel/variant set).
  - campaign_22 (`CHAGEE`): `ad_103`, `ad_104`, `ad_106` each point at 3 files.
- Ad type split: 92 video ads, 121 image ads, 8 text ads, 0 ads with both.
- Video ads with segment metrics: 75/92. The 17 without segment data still have deliveries; if a question asks about segment retention for one of them, the data is absent.

Media is not decorative: video ads are the only ones with `video_starts` and segment retention, and several sample questions require reading actual creative (e.g. "read the actual peer creative", "compare CTA clicks per 100 playbacks at the opening vs the later selector", "pull the actual copy… show what the two selected messages emphasize").

---

## 9. The 37 sample requests and worked answers

### 9.1 What the sample set is for

Each sample pairs a request with a human answer, so it doubles as a **specification**: it shows the expected reasoning depth, which evidence gets cited, how much of the candidate set appears in `decision_metrics_json`, and what a legitimate "do not spend" answer looks like.

### 9.2 How the worked answers are built (reverse-engineered)

1. **Enumerate candidates.** All (eligible ad, eligible scope) combinations for the case. Ineligible scopes are excluded from allocations but can still appear as evidence (e.g. cap $0, ineligible audiences). `decision_metrics_json` in the samples lists both eligible and $0-cap scopes (case_03 lists scope_115 even though its cap is $0).
2. **Filter by evidence timing.** Use only reports with `reported_on ≤ as_of`. A pending report can be mentioned (and often is, in the rationale) but cannot justify an allocation.
3. **Filter by guardrail.** Compute the secondary rate from numerator/denominator and apply the operator. A candidate that fails loses even if its cost per outcome is best (case_01 Boston video: $6/order but 12% uninstalls vs a 10% limit → rejected).
4. **Rank by objective.** cost per confirmed outcome, net value per dollar, or raw confirmed count.
5. **Apply caps.** Scope cap first, then ad-level cap (`ad_limits`), then the remaining budget. Allocate in priority order; leftovers become `unallocated_budget_usd`.
6. **Produce extras when asked.** Creative recommendation (with segment reference and timestamp), proposed comparison (arms, varied, held fixed, decision rule, cost, fit), and evidence refs.

### 9.3 JSON shapes that vary

- `decision_metrics` entries: 266 have `spend_usd` and `qualifying_outcomes`, 4 (the zero-allocation cases) omit them. Some cases report only the few candidates examined (case_33 has 1 metric), others report the full grid (case_03 has 10).
- `creative_recommendations`: 4 entries have all six fields, 2 have only `ad_variant_id/element/proposed_change`, 1 has an added `reference`. So the extra fields are optional; the first three are the core.
- `comparisons`: analyzed ones carry `finding`; proposed ones carry `decision_rule` (and sometimes `estimated_cost_usd`, `available_for_test_usd`, `fits_budget`). Proposed comparisons use `comparison_id: null`.
- `evidence_refs.detail`: short human-readable statements such as `"Boston video had 3 uninstalls from 25 reviewed installs"`, `"Lowest cost per attended qualified token spend demo…"`, `"Eligible placement in the Northeast. Spend cap $69."`.

### 9.4 Question archetypes across the 37 samples

| Archetype | Samples | What makes it hard |
|---|---|---|
| Straight cost-per-outcome selection with independent caps | 05, 06, 07, 09, 10, 18, 19, 20, 21, 22, 23, 26, 28, 31 | Two markets, different caps, sometimes the same ad in both |
| Best cost but fails the guardrail → pick the compliant ad | 01, 08, 11, 14, 15, 16, 17, 25, 27 | Requires computing the rate, not trusting ranking |
| Pending report after cutoff blocks a candidate | 04, 13, 19, 22, 24, 34 | Must state the settle date vs the decision deadline |
| Ineligible audience / wrong geography carries the headline number | 02, 15, 29, 33 | The impressive count comes from a scope you cannot book |
| $0 cap or exhausted placement | 03, 13, 26, 34, 35 | "Eligible" does not mean "fundable" |
| Gap-to-limit arithmetic ("how many more failures could it tolerate") | 03, 08, 21, 25, 28 | Interval arithmetic on the reviewed denominator |
| Net value / retained-order economics | 12, 27 | Needs `outcome_value_usd`, returns, and spend |
| A/B comparison must be reconstructed | 01, 32 | Read `ab_tests`, separate what changed from what was held fixed |
| Creative/video evidence | 01, 30, 32, 34 | Segment timestamps, CTA-per-100-playbacks |
| Peer creative borrowing | 33 | Read peer copy, find the bundled incentive, explain confounding |
| Zero budget | 34 | Answer is "hold", plus a test proposal with a timestamp |
| Tiny budget / experiment affordability | 32, 35, 636, 637 | $40 budget; $25-per-arm minimum vs remaining balance |

### 9.5 Deep dives on the seven requested cases

#### case_01 — Starbucks, `campaign_03`, as_of 2026-06-05, deadline 2026-06-07, budget $180

- Scopes: Seattle `scope_29` (cap $110), Boston `scope_110` (cap $70), both "new eligible iPhone customers", Facebook feed.
- Four deliveries, two ads: `ad_13` (video, 1,040 video starts) and `ad_12` (text). An `ab_tests` comparison `ab-test_01` ran video vs text in Boston and is already analyzed.
- Boston: video is $6 per fulfilled order but 12% uninstalls (3/25) vs a 10% limit → fails. Text is $9 per order, 4% uninstalls → passes.
- Seattle: video passes at 3.33%. Text's uninstall report is **pending**, `settles_on` 2026-06-08 — one day after the deadline → cannot change today's booking, though it is listed as `pending` in the metrics.
- Worked answer: $55 on `ad_12`/`scope_110`, $110 on `ad_13`/`scope_29`, $15 unallocated. The Boston number is not arbitrary: `ad-limit_01` caps `ad_12` at $55 on that scope (scope cap is $70), so the $55 allocation is the binding limit. One creative recommendation (opening shot, reference `00:03–00:04`, source `video-segment_02`), two comparisons (one analyzed, one proposed with a decision rule), 13 evidence refs.

#### case_02 — IKEA, `campaign_01`, as_of 2026-01-17, deadline 2026-01-20, budget $171

- Scopes: Chicago `scope_35` **ineligible**, Chicago `scope_40` eligible cap $77, New York `scope_54` eligible cap $77, Stockholm `scope_64` ineligible.
- The "30 Chicago kit requests" in the question come from `delivery_20` on the ineligible `scope_35` (ad_03, count = 30). So the city name alone points at the wrong row: same city, two scopes, different eligibility.
- Worked answer: $77 on `ad_05`/`scope_54`, $77 on `ad_04`/`scope_40`, $17 unallocated. Rationale: Chicago's 30-request line was an ineligible audience; ad_04 had 19 eligible requests and a 5% rejection rate.

#### case_03 — Target, `campaign_02`, as_of 2026-12-11, deadline 2026-12-13, budget $185, objective `max_confirmed_outcomes`

- 20 deliveries across 4 scopes: Twin Cities `scope_50` (ineligible), Chicago `scope_76` (eligible, cap $73), Chicago `scope_111` (ineligible), Twin Cities `scope_115` (eligible, cap **$0**).
- Chicago ads: `ad_06`, `ad_07`, `ad_08`, `ad_09`, `ad_11`. `ad_08` has the most fulfilled units but 4 late orders out of 23 = 17.4% → fails the 6% ceiling. `ad_06` has 1 late order out of 24 = 4.17% → passes.
- The question asks for the **maximum tolerable** late orders: 6% of 23 = 1.38, so at most 1 late order; 2 would be 8.7%.
- Twin Cities `scope_115` is eligible with a $0 cap → no money can go there.
- Worked answer: $73 on `ad_06`/`scope_76` only; $112 unallocated. `ad_11`'s secondary is pending (`settles_on` 2026-12-12, one day after as_of), and a post-cutoff row exists at 2026-12-12 showing 0/12 — a textbook "future evidence" trap.

#### case_04 — Starbucks, `campaign_03`, as_of 2026-05-26, deadline 2026-05-28, budget $165

- Seattle only: `scope_69` (eligible, cap $81); `scope_32` is existing-app-user traffic and ineligible; Boston `scope_103` is eligible but cap $0 and "closed for this buy".
- `ad_16` costs $3.94 per fulfilled first order and passes the 14% uninstall limit. `ad_15` would cost $5.85 and its uninstall report is pending; the question asks whether it *would* win if it cleared — it would not, so the pending status is not even decisive.
- Worked answer: $81 on `ad_16`/`scope_69`, $84 unallocated. The rationale does the counterfactual check explicitly.

#### case_13 — Ramp, `campaign_12`, as_of 2026-01-19, deadline 2026-01-22, budget $200

The cleanest "blocked on both sides" case:

- Northeast `scope_105` (cap $69) and West Coast `scope_25` (cap $85) are eligible; Instagram counterparts `scope_60`/`scope_112` are ineligible.
- Northeast settled options all fail the 15% no-show limit: `ad_57` 25% (5/20), `ad_54` 25% (2/8), `ad_55` 28.57% (4/14). `ad_56` is pending, `settles_on` **2026-01-20**, which is before the deadline → revisit candidate.
- West Coast settled options also fail: `ad_54` 19.35% (6/31). The remaining West Coast reports settle **2026-01-23**, one day *after* the deadline → blocked entirely.
- Worked answer: **zero allocations, $200 unallocated**, and the rationale names the revisit candidate and its date. This is the model for "give the amount that can be committed today."

#### case_33 — Flipkart, `campaign_19`, as_of 2026-11-18, deadline 2026-11-21, budget $50

- One scope: Hyderabad `scope_124` (eligible, cap $50). One client delivery: `ad_85`, $40, 10 fulfilled first paid delivered orders, 2/50 = 4% delivery failures.
- The peer ask: Meesho `ad_91` copy = "Get up to 35% off on your first order! Also enjoy Free Delivery, Cash-on-delivery, Easy returns" with a *separate flight* that also ran a first-order discount. So at least one bundled incentive (free delivery) is visible, but the peer's result cannot be a fair benchmark because multiple offers changed at once and the flight differed.
- Worked answer: $50 on `ad_85`/`scope_124`; one **proposed** comparison testing the delivery line with client audience, price, and offer held fixed; 8 evidence refs (the minimum observed).

#### case_34 — Starbucks, `campaign_03`, as_of 2026-06-15, deadline 2026-06-17, budget $0

- One scope: Seattle `scope_125`, cap $0. One delivery: `ad_13`, $54, 9 fulfilled orders, 42 attributed installs, 3/42 = 7.14% uninstalls.
- Video segment comparison: opening segment draws 0.71 CTA clicks per 100 playbacks; the later pickup-time selector draws 5.28 per 100 (29 clicks / 549 playbacks at that point).
- Worked answer: **no allocation**, $0 unallocated, one creative recommendation to make the pickup selector the opener, one proposed test with a timestamp and a decision rule ("switch if fulfilled first orders improve while uninstalls stay ≤10%").

#### Two small-budget experiment cases worth noting

- **case_35 (Renault, $70):** cheaper `ad_75` has a $0 cap; `ad_76` costs $5 per attended drive and can take $50. Allocate $50, leave $20, and ask the dealer to reopen the cheaper placement with its historical cost as support.
- **case_636 / case_637 (GitHub, $150, same as_of and question family):** `ad_139` is $3.06–$3.75 per verified workflow and passes the 6% failure limit; cheaper `ad_142` fails at 8.33%. The rollout cap consumes $90 or $120. Then the $25-per-arm test either fits with $10 spare (636) or falls $20 short (637). Same data, different budget request → different answer. This pair shows that the answer is a function of the *request*, not just the campaign.

### 9.6 End-to-end trace (case_01)

```
case_01 (request: campaign_03, as_of 2026-06-05, budget 180, limit 10%)
  → case_scopes: scope_29 (Seattle, cap 110, eligible), scope_110 (Boston, cap 70, eligible)
      → delivery_report: delivery_01/02 (Boston, ad_13 video / ad_12 text), delivery_03/04 (Seattle, same ads)
          → outcome_reports: outcome counts → cost per fulfilled order (6 / 9 / 6 / 10)
          → secondary_reports: uninstall rates (12% / 4% / 3.33% / pending)
          → ab_tests: ab-test_01 → video vs text finding
          → video_segment_metrics: video-segment_02 → opening at 00:03–00:04
          → ad_limits: ad-limit_01 → Boston text capped at $55 (binds the 55 allocation)
  → answer: allocate 55 + 110, leave 15; reject Boston video on guardrail; cite 13 records
```

---

## 10. Recurring traps (the actual difficulty of the task)

1. **Cutoff discipline.** 64/500 cases have reports after `as_of`. Pending rows name their `settles_on`; the question often tells you whether that date beats the deadline.
2. **Same city, two scopes, different eligibility.** `case_02` is the canonical example. Match on `scope_id` after checking `eligible`, never on the region string alone.
3. **Same audience string, different scope.** Several regions have multiple rows per platform; only one may be eligible.
4. **"Eligible" ≠ "bookable".** 29 eligible scopes have a $0 cap; `remaining_capacity = 0` blocks others.
5. **Two cap systems.** Scope cap and ad-level cap both apply; the tighter one wins.
6. **Best headline number fails the guardrail.** The most common design pattern (01, 08, 11, 14, 15, 16, 17, 23, 25, 27).
7. **Aggregate vs signed-report quality.** `measurement_definition` distinguishes signed reviews from planning-deck attributions, dashboard placeholders, partial exports, and rolling exports with duplicates. Some outcome rows are explicitly labeled as not controlling the decision.
8. **Unit of counting.** Households (AT&T, four lines), units (Target), orders (Starbucks), companies (Ramp), workspaces (Fanout), merchants (Stripe). The brief's qualifying-outcome sentence is the authority.
9. **Peer data is not a benchmark.** Peer rows have different creative bundling, different spend scale, and sometimes a different campaign; `ad_source` must be checked.
10. **Budget is a request slice.** Don't compare it to the brief total, and don't allocate more than `sum(allocations) + unallocated = budget`.
11. **Testing allowance vs remaining budget.** A proposed test must fit the money left after the base booking, at the stated per-arm cost.
12. **Snapshot history.** 165 (delivery, event) pairs have two reports and 2 have three; use the latest one at or before `as_of`, not the maximum or the first.

---

## 11. What a scored answer must contain (from the contract + samples)

- One row per scored `case_id`, exact header as in `output.csv`.
- `allocations_json`: only eligible, fundable (ad, scope) pairs; dollars within both caps; sum + unallocated = request budget.
- `decision_metrics_json`: the per-candidate primary value and secondary rate, with `status` (`confirmed` / `pending`) and `meets_limit` (true / false / null).
- `creative_recommendations_json`: only when the question asks for a creative/test change; element, proposed change, optional reference/timestamp/source.
- `comparisons_json`: analyzed comparisons only when an `ab_tests` row is visible at cutoff; otherwise a proposed test with arms, varied, held fixed, decision rule, and (when asked) cost and fit.
- `evidence_refs_json`: `source_id` + human-readable `detail`, covering the records behind the claims (the samples average ~20 refs per case).
- `rationale`: plain English, naming the rejected alternative and why.

---

## 12. Quick reference numbers

| Fact | Value |
|---|---|
| Files / size | 131 / 26.3 MB |
| Scored requests / sample requests | 500 / 37 |
| Campaigns / briefs | 30 / 30 |
| Scopes (total / case / peer) | 1,239 / 1,194 / 45 |
| Scopes eligible / ineligible | 726 / 468 |
| Eligible scopes with $0 cap | 29 |
| Ads (total / client / peer) | 221 / 207 / 14 |
| Ads by use (shared / full-only / sample-only / peer-only) | 84 / 79 / 44 / 14 |
| Video / image / text ads | 92 / 121 / 8 |
| Media files / referenced paths | 88 / 240 (88 distinct, 0 missing, 0 orphan) |
| Deliveries (total / full cases / sample cases / peer) | 2,155 / 1,584 / 526 / 45 |
| Delivery date range | 2025-02-18 … 2026-12-09 |
| Total recorded spend | $1,113,375.40 |
| Outcome rows (funnel / outcome) | 4,571 (2,289 / 2,282) |
| Distinct events (funnel / outcome) | 41 / 41 |
| Pending outcome / secondary rows | 62 / 77 |
| Secondary rows / metrics | 2,193 / 61 |
| A/B comparisons / rows | 98 / 210 (all 2 arms) |
| Video segment rows / deliveries | 594 / 270 |
| Ad-limit rows / with capacity | 792 / 18 |
| Cases with post-cutoff reports | 64 / 500 |
| Duplicate question occurrences | 171 / 500 |

---

## 13. How to reproduce

All profiling was done with two read-only mechanisms:

```python
# CSVs
pd.read_csv(path, encoding="utf-8")

# SQLite, guaranteed no write
sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
```

The ad-hoc scripts live in the temp workspace (`%LOCALAPPDATA%\Temp\opencode\orch_stage2_*.py`), not in the repository, because they are investigation scaffolding rather than deliverable code. Nothing in the dataset directory was written to. The official checkout's Git status was re-checked after the investigation and remains clean.

---

## 14. Uncertainties and things I could not determine

1. **Exact grading rubric.** `output_json.md` defines fields and types, but not the tolerance for wrong-but-close allocation splits or the exact weight of evidence citations. The 37 samples are the best available guide.
2. **How strict `evidence_refs` matching is.** Samples cite 8–27 records with human-written details; it is unknown whether the grader checks ID sets, counts, or only that the rationale is grounded.
3. **`remaining_capacity` units.** The column is an integer with no unit label. Reasons suggest "stock units" or "slots", but this is inferred, not stated.
4. **Whether `ad_limits` rows apply to future bookings or only historical deliveries.** `effective_on`/`reported_on` exist, and some reasons say "cleared up to $55 of additional spend", which implies forward-looking; the exact semantic is not documented.
5. **The relationship between brief testing allowance and the $25-per-arm test cost.** Samples use $25 explicitly in the question text, but no table stores a per-arm cost.
6. **Whether campaign brief totals are meant to be reconciled anywhere.** Request budgets deliberately exceed brief totals by 3–6×, so the two are not additive; the intended reading (request budget = remaining slice) is inferred from wording and from the worked answers.
7. **Media file contents were not opened/decoded.** Only existence, type, and reference coverage were verified. Visual content (what is actually in each JPG/MP4) is unknown beyond filenames and the copy text in `ads`.
8. **Empty `output.csv` row expectations.** No example of a fully formatted scored row exists; only samples.
9. **Timezone of report dates.** All dates are plain `YYYY-MM-DD` strings with no timezone; deadline comparisons are day-granular. Whether a report "arrives" at start or end of day is not stated.
10. **The 108 unused case IDs** in `case_36`–`case_643` are simply absent from both requests and scopes; why they were removed is unknown and irrelevant to scoring, but worth noting so nobody assumes contiguous IDs.
