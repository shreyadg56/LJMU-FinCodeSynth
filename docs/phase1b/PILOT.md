# Phase 1B – two-workflow pilot

This doc covers section 4 of the supervisor's Phase 1B deliverables: build the two-workflow pilot end to end,
with contract-first task design, SQL and Pandas fixtures generated from the same typed data, hand-derived
expected outputs, and negative controls that the benchmark evaluator must reject for the expected reason. The
generated evidence is in [`reports/phase1b/pilot/Pilot_Report.md`](../../reports/phase1b/pilot/Pilot_Report.md).
Every figure quoted below comes from that report or from `pilot_results.json`.

**Result (from the report):** `Pilot exit check: PASSED`. There are 2 contracts with every required section and
4 reference implementations. All 8 reference runs (clean and edge-case fixtures) pass. 20 of 20
negative-control implementations (10 controls × SQL/Pandas) are rejected for the expected reason. SQL/Pandas
parity holds on all 4 fixtures, the oracle reproduces both hand-derived outputs, and CSV/SQLite fixture parity
holds on all 4 fixtures. The follow-up cases also pass: 8/8 reference runs, and 10/10 control implementations
are rejected as expected.

## How to run

```bash
PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.pilot.run            # writes reports/phase1b/pilot/
PYTHONPATH=src .venv-py313/bin/python -m pytest -q tests/test_phase1b_pilot.py
```

The run takes a few seconds. It writes:

* `fixtures/<fixture_id>/` – one CSV per table, `fixture.sqlite` and `fixture.json`;
* `records.jsonl` – v2 records `FCS2-PILOT-*`;
* `pilot_results.json` – every run, check and contract;
* `pilot_results.csv` – one row per implementation × fixture;
* `traces/` – one passing and one failing `Scorer.trace` per language;
* `Pilot_Report.md` – rendered from the JSON.

Reruns are byte-identical except the `environment` block of the JSON. The test suite reruns the pilot and
compares the output with the committed files.

## Code

| module | role |
|---|---|
| `src/fincode_synth/pilot/contracts.py` | Contracts, written first: input schemas, joins, filters, calculation, output and grain, rounding, NULL, duplicate and invalid-row rules. Also declares each negative control and the evaluator outcome expected on each fixture. |
| `src/fincode_synth/pilot/fixtures.py` | Seeded clean fixtures (generator invariants asserted) and hand-written edge-case fixtures, materialised with `tasks.fixtures.materialise`. |
| `src/fincode_synth/pilot/oracle.py` | Independent pure-Python `Decimal` oracle for the clean fixtures. `HAND_DERIVED` holds the edge-case outputs as literal constants with the worked calculation, and the oracle must reproduce them. |
| `src/fincode_synth/pilot/references.py` | One SQL and one Pandas template per workflow. The reference uses the defaults. Each negative control changes exactly one template argument, so it is a single-defect mutant. |
| `src/fincode_synth/pilot/run.py` | Validates the references with `tasks.build.validate_family` and emits records with `emit_records`. Scores every implementation with `evaluation.v2_harness.Scorer(fixture_root=…)`, then checks parity and writes the outputs. |

The follow-up cases (fiscal-period boundary, missing values) live in the same modules, in sections marked
*follow-up*, so there is no separate `follow_up.py`.

## The two contracts

| | Posted transaction totals (`posted_totals`) | Regional margin, net-sales basis (`regional_margin`) |
|---|---|---|
| inputs | `transactions` (raw feed; `line_id` surrogate PK, `txn_id` may repeat) and `accounts` | `sales_lines` (`line_id` PK) and `branches` |
| join | `transactions.account_id = accounts.account_id`, inner, many-to-one | `sales_lines.branch_id = branches.branch_id`, inner, many-to-one (FK enforced) |
| filters | `status = 'posted'`; account must exist; `currency` and `amount` not NULL | lines with NULL `cost_of_sales` excluded from **both** totals |
| calculation | `posted_txn_count` = number of transactions; `total_amount` = sum of `amount` in its own currency | line `net_sales = gross_sales − COALESCE(discount_amount,0) − COALESCE(returns_amount,0)`; `cost = cost_of_sales`; `margin_pct = 100 × (Σnet − Σcost) / Σnet` (ratio of sums, from unrounded totals) |
| output / grain | `account_type, currency, posted_txn_count, total_amount`, one row per (account_type, currency) | `region, currency, net_sales, cost, margin_pct`, one row per (region, currency) |
| rounding | `total_amount` 2 dp | `net_sales`, `cost` 2 dp; `margin_pct` is a **percentage with 2 dp** (39.13 = 39.13 %) |
| duplicates | exact duplicate (same `txn_id`, identical other columns) counted once; **conflicting** duplicate (same `txn_id`, any difference) → every row of that `txn_id` excluded; resolved on the whole feed before filtering | none (each line is a distinct sale) |
| NULLs / invalid rows | NULL amount or currency → excluded; NULL or unknown account → excluded; non-posted (pending, failed, reversed) → excluded | NULL discount/returns → 0; NULL cost → line excluded; all-NULL-cost group → no row; Σnet rounding to 0.00 → `margin_pct` NULL |

### Design decisions and why

* **Conflicting duplicates are excluded entirely.** If one `txn_id` arrives with two versions (75.00 and
  57.00), the correct version can't be known. Summing both, or letting "first row wins", would publish an
  unverifiable number, so the transaction is excluded as a data-quality exception. Duplicate resolution runs
  before the status filter, so a posted/pending pair of the same `txn_id` also counts as a conflict.
* **Missing accounts and NULL measures are excluded, never defaulted.** Without an account there's no
  account type. Without a currency the amount can't be placed in a currency group. Amounts are never
  zero-filled.
* **Two different NULL semantics in the margin workflow are intentional.** A NULL discount or return means
  "none recorded", so it counts as 0, which is the point-of-sale source convention. A NULL cost means
  "unknown", so the line is left out of both net sales and cost. Treating unknown cost as 0 would overstate
  the margin.
* **Zero net sales give a NULL margin.** "Zero" means the total rounds to 0.00. The output is never 0 % or
  ±∞. In the edge fixture the zero-net group is a 100 % promotional discount (APAC/JPY).
* **Margin is a ratio of sums.** The hand-derived EMEA/GBP case has lines with net 2,000/cost 1,200 and net
  300/cost 200. The margin is 39.13 %; an average of the line margins would give 36.67 %, and a
  gross-sales denominator would give 35.71 %. The report shows all three values as observed in both
  languages.
* **Cross-currency control keeps the output schema.** It drops currency from the GROUP BY but still outputs
  `MAX(currency)`, so it is rejected for `row_count`, not trivially for `column_count`. The shape-only variant
  would be `column_count`.
* **Adding branch region to the grain is a `column_count` rejection** because there is an extra output column.
  The edge fixtures also split groups across branch regions, so the row count would change too.
* **Rounding ties are avoided by construction.** SQLite `ROUND`, NumPy rounding and the `Decimal` oracle
  (half-up) agree only away from ties. The clean generator asserts that no margin falls on a 2-dp tie, and
  parity is checked with zero tolerance.
* **Clean banking fixture size.** It has 306 feed rows, not ~200. That size ensures every account type ×
  currency group has at least 2 posted transactions in both calendar Q1 and fiscal Q1, which the follow-up
  controls rely on. The generator asserts this.

## Negative controls (expected = observed in the report)

| workflow | control | clean fixture | edge-case fixture |
|---|---|---|---|
| posted_totals | `cross_currency` | row_count | row_count |
| posted_totals | `double_count` (no de-duplication) | pass – the clean feed has no repeats | value_mismatch (savings/USD 3 / 450.00 vs 2 / 350.00) |
| posted_totals | `conflicting_duplicates_kept` (SELECT DISTINCT only) | pass – no conflicting `txn_id` | value_mismatch |
| posted_totals | `branch_region_in_grain` | column_count | column_count |
| posted_totals | `non_posted_included` | value_mismatch | value_mismatch |
| regional_margin | `cross_currency` | row_count | row_count |
| regional_margin | `gross_sales_denominator` | value_mismatch | value_mismatch |
| regional_margin | `average_of_line_margins` | value_mismatch | value_mismatch (EMEA/GBP 36.67 vs 39.13) |
| regional_margin | `branch_region_in_grain` | column_count | column_count |
| regional_margin | `zero_net_sales_as_zero` | pass – no zero-net group | null_mismatch |

Each control is checked in SQL and Pandas. The two versions return identical results (20 of 20 control ×
fixture runs), so each control carries the same defect in both languages.

## Follow-up cases

* **Fiscal-period boundary (`fiscal_boundary`).** This applies the posted-totals rules to fiscal Q1 of
  FY2025/26: the fiscal year starts 1 April, and Q1 is `posting_date` 2025-04-01 to 2025-06-30 inclusive.
  Transactions are assigned by `posting_date`, not `txn_date`. The boundary fixture has postings on 31 Mar,
  1 Apr, 30 Jun and 1 Jul, plus transactions initiated on 31 Mar/30 Jun but posted on the next day. It also has
  a calendar-Q1 posting and a posted row without a posting date. Controls: `transaction_date_basis` →
  value_mismatch; `calendar_quarter` → value_mismatch on clean and row_count on the boundary fixture;
  `end_date_exclusive` → value_mismatch.
* **Missing values (`missing_values`).** This reuses the `regional_margin` contract and references unchanged
  on a fixture with NULL discount, NULL returns and NULL costs. One group has no known cost, and one group's
  net sales become zero once a NULL-cost line is excluded. Controls: `null_cost_as_zero` → row_count (EMEA/EUR
  appears); `null_adjustments_propagate` → value_mismatch (EMEA/GBP net sales 200.00 instead of 1,650.00).

## Records

Each contract gives one SQL and one Pandas v2 record (`FCS2-PILOT-BANKING-0001`, `-RETAIL-0002`,
`-BANKING-0003`, `-RETAIL-0004`, variant `01`). The contract text is in `schema.business_context.definitions`.
Edge-case tests carry the hand-derived expected output with `ground_truth: "hand_derived"`; clean tests carry
the oracle output (`independent_oracle`). The report shows that all records pass `common.records.validate_record`
and every `tasks.build` validation gate. The pilot records are not part of the frozen v2.0 corpus.
