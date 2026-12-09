# 1D – UCI Online Retail II paired source (`uci_retail`)

Module `src/fincode_synth/paired/sources/uci_retail.py`; rule helpers and the family factory are in
`paired/sources/_uci_common.py`; tests are in `tests/test_phase1_paired_uci.py`. All records are
evaluation-only (slice `paired_real_world`, corpus `paired_financial`).

```
PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.paired.generate --only uci_retail --out data/interim/paired_uci
```

**Result:** 109/109 families kept, 0 rejected; 996 records (498 SQL + 498 Pandas) from 35 templates.
A run takes about 1 min 52 s, and two runs give a byte-identical `tasks.jsonl`.

## Source and provenance

The source is UCI dataset 502 (CC BY 4.0), read from the 1B parquet. 1B took the workbook from the
pinned Hugging Face mirror `michaelmallari/online-retail-ii@433602ba…` (xlsx sha256 `bcbe73b3…`)
because the gateway blocks the official zip. The mirror matches the UCI metadata, but byte identity
with the UCI file is unverified. `SOURCE.source_version` holds the mirror revision, and
`SOURCE.notes` records the provenance and derivations. Every spec carries `source = dict(SOURCE)`
with `data_origin = "derived"`.

## Fixtures

All three fixtures share one schema:

- **`transactions`:** the eight published columns in snake_case, values unaltered, plus `line_id`,
  an added surrogate key (the 1B workbook line number). Blanks and case in codes and descriptions
  are kept, and missing customers stay NULL.
- **`stock_code_types(stock_code PK, code_type, is_product)`:** a derived dimension (UCI-027) with
  one row per code present, labelled as not published. `transactions.stock_code` is a foreign key to
  it.

| fixture | kind | lines | codes | construction |
|---|---|---|---|---|
| `uci_retail__real_2010q4` | real_sample | 179,594 | 3,440 | every line 2010-10-01..12-31 after the sheet-overlap rule |
| `uci_retail__real_2011h1_sample` | real_sample | 89,803 | 3,270 | 2011-01..06; seeded 45 % of customers + 45 % of anonymous invoices; whole invoices kept |
| `uci_retail__edge` | edge | 56 | 23 | hand-crafted |

**Sheet-overlap rule (UCI-002).** I recomputed this independently: later-sheet lines dated at or
before the earlier sheet's last timestamp (2010-12-09 20:01) are dropped. That is 22,523 lines, the
same as 1B. Without it, every line from 1–9 December would be an exact duplicate.

**How the real fixtures differ:** peak quarter against post-Christmas half-year, full population
against a sample, and different code sets. Only Q4 contains the A528059 bad-debt line
(−38,925.87 GBP).

**Edge fixture contents:**

- **Cancellations:** an exact same-day offset, a partial return, a return by a customer who never
  bought the item, a cancellation dated before its sale, a return without a customer, and a
  month-end offset.
- **Non-product and bad-debt lines:** every non-product code family (including lower-case `m` and
  PADS at 0.001) and their reversals, plus an `A` bad-debt line.
- **Stock adjustments and zero prices:** stock adjustments with NULL and free-text notes, a
  zero-price-only invoice and a carriage-only invoice.
- **Duplicates:** exact duplicates, two with NULL keys, and a near-duplicate with a trailing blank.
- **Text:** messy description whitespace and case, and the codes `85123a`, `'47503J '` and
  `DCGS0058`.
- **Dates:** an invoice spanning midnight and a month-end, and a gap month (no March).
- **Other:** one customer with two countries, and ranking ties.
- **No exact-midnight timestamps**, so canonicalisation cannot turn a timestamp into a date.

## Anomaly treatments (rules UCI-001 … UCI-027)

**Line classes (UCI-011).** Each line gets one class, first match wins:

1. `A` invoice → bad-debt adjustment;
2. `C` invoice → return (product code) or non-product reversal;
3. non-product code → non-product;
4. quantity < 0 → stock adjustment;
5. price = 0 → zero-price;
6. otherwise → sale.

**Other rules:**

- **Net product sales (UCI-006/007/008):** sale lines plus returns.
- **Missing customers (UCI-012):** counted in sales and order totals, never in customer metrics.
- **Orders (UCI-014/017):** an invoice with at least one sale line, dated by its earliest line, so
  an invoice that crosses midnight is counted once.
- **Duplicates (UCI-013):** all eight columns must match, NULL = NULL, no trimming; when a task asks
  to de-duplicate, the lowest `line_id` is kept.
- **MoM growth (UCI-025):** compared with the previous calendar month, NULL across gaps.
- **Top-N (UCI-021):** ranked on the value rounded to 2 dp, ties broken by id ascending.

**Never done:**

- prices are never imputed;
- countries are never normalised;
- descriptions are edited only in the description-standardisation tasks;
- there are no profit, margin or budget tasks, because the data has no cost fields. A test
  enforces this.

## Templates (35 templates, 109 families; edge families in brackets)

| category | templates (families) | difficulty |
|---|---|---|
| aggregation | net_sales_by_month 5(5), net_sales_by_country 4(3), top_products_by_net_sales 4(4), cancellation_summary 3(3), top_returned_products 3(3), customers_orders_by_month 3(3), top_customers_by_net_spend 4(4), first_purchase_cohort 3(3), order_frequency_distribution 3(3), weekly_net_sales 3(3), price_band_mix 2(0) | basic–intermediate |
| calculation | return_rate 4(4), repeat_customer_rate 4(4), order_value_metrics/AOV 4(3), country_share 3(3), mom_growth 3(3) | intermediate; MoM advanced |
| reconciliation | offset_pair_matching 3(3), unmatched_returns 3(3), sales_bridge_reconciliation 3(3) | advanced; bridge intermediate |
| validation | line_class_summary 3(3), customer_multi_country 2(2), invoice_multi_timestamp 2(2), missing_customer_share 3(3), zero_price_lines 2(2), stock_adjustment_lines 2(2), duplicate_lines_report 3(3), stock_code_format_validation 2(2) | basic–intermediate |
| cleaning | dedup_net_sales 3(3), description_standardisation 3(3) | basic–intermediate |
| filtering | daily_net_sales_window 4(4), large_orders_by_month 3(2) | basic |
| loading | invoice_date_parts 3(2), invoice_prefix_parsing 3(3) | basic |
| reshaping | country_month_pivot 4(3) | advanced |
| joining | non_product_lines 3(3) | basic |

**Fixtures per family.** Every family runs on both real fixtures. The 102 families that target an
edge case also run on the edge fixture and are tagged `financial_edge_case`. The other 7 use
thresholds or country lists the edge fixture cannot populate, or are price-band and hour profiles.

**Intent variants.** Each family has `formal` plus a seeded 3–4 of the other five styles. Ambiguous
variants are `resolved_by_context`, and the date-window families add `as_of_date`. Every variant
names the output columns in order; ordered tasks also state the sort and the tie-break.

## Counts (records)

- **By category:** aggregation 344, validation 174, calculation 166, reconciliation 78, filtering 62,
  cleaning 56, loading 54, reshaping 38, joining 24.
- **By difficulty:** intermediate 546, basic 332, advanced 118.
- **By style:** formal 218, business_terminology 164, abbreviated 158, ambiguous 158, compound 154,
  conversational 144.

## Validation evidence

**Oracles.** These are pure Python over `Fixture.rows()`, built from the rules and never from the
references.

**SQL against Pandas.** Compared directly with each family's comparison rules, the references agree
on 109/109 families on each real fixture and 102/102 on the edge fixture.

**Wrong references.** Four plausible-but-wrong references fail on the edge fixture:

- net sales that include postage and fees;
- a duplicate count using pandas' default `dropna`;
- MoM growth via `LAG`. This one passes on the real quarter, so only the edge fixture catches it.
- offset matching without the date order.

**Hand checks.** The tests also check hand-derived expected values for offsets, unmatched returns,
duplicates, the gap month, the cross-midnight invoice, the tie-break and the merging of
stock-adjustment notes.

## Robustness choices and limitations

**Thresholds.** Float sums depend on summation order: one real order sums to 499.9999999999999
naively but 500.0 in SQLite and pandas. Threshold filters therefore compare values rounded to 2 dp,
and the intent says so. `ROUND` is otherwise used only where a task asks for it.

**Q4 size.** At 179.6k lines it is above the ~150k guidance. I kept it because a full quarter keeps
the real population and the runtime is under 2 minutes.

**Edge-only behaviours.** The real fixtures contain no gap months and no midnight-spanning invoice,
so those behaviours are tested only on the edge fixture.

**Return matching.** Cancellations never reference their invoice, so offset and unmatched matching
(UCI-023) are heuristic and scoped to the data provided. The sample fixture therefore shows more
unmatched returns.
