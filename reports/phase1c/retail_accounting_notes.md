# Phase 1C – synthetic v2: retail and accounting databases

**Code:** `src/fincode_synth/synthetic_v2/domains/{retail_pos,ecommerce_orders,gl_accounting,receivables}.py`, with shared helpers in `_retail_acc_common.py`. Tests are in `tests/test_phase1_synth_retail_acc.py`.

**Trial build:** `generate --only retail_pos ecommerce_orders gl_accounting receivables --out data/interim/synth_v2_retail_acc`
- 282 families, 0 rejected.
- 1,009 SQL and 1,009 Pandas records.
- 51 templates and 16 fixtures.
- About 14 s.
- Byte-identical `tasks.jsonl` across two runs.

## Schema design

All columns are typed and carry a description, unit, allowed values (generated as CHECK constraints) and additivity. PK/FK (including composite keys and self-FKs) are enforced on clean fixtures.

- **retail_pos** (GBP reporting):
  - stores, products, customers, fiscal_calendar
  - sales_headers: completed/cancelled, multi-currency
  - sales_lines: sale/return lines linked to the original transaction; discount and tax held separately
  - fx_rates: daily rates with gaps
  - pos_feed_raw: all-text feed
- **ecommerce_orders** (EUR reporting):
  - SalesOrder and OrderLine
  - Payment: attempts, captures, failures, split tender
  - Refund: processed/rejected
  - Shipment: multi-parcel, NULL while in transit
  - FxMonthlyRate: monthly rates, with EUR = 1 rows
- **gl_accounting**: double-entry ledger.
  - Chart of accounts: TEXT codes, account type, normal balance, contra accounts 1590/4090, non-postable header accounts.
  - Cost centres.
  - Open/closed fiscal periods with close dates.
  - Journal headers: source, category, posted/parked status, reference, reversal link, entry date.
  - Journal lines: exactly one positive side.
  - Budgets by period × account × cost centre.
- **receivables**:
  - customers: terms, billing currency, credit limit, collector
  - invoices: net + tax = gross, status snapshot, write-off date
  - credit_notes, receipts
  - allocations: dated cash application
  - remittance_import: all-text

## Rules (69 ids)

- RET-001..019, ECO-001..017, ACC-001..015, AR-001..012.
- Shared FX-001..005 and FX-010, held as identical objects so the generator's merge never conflicts. No ids collide with the banking, trading, risk or regulatory modules.

Key definitions:
- **Net sales** = gross − discounts − returns. Tax is excluded, and cancelled transactions are excluded.
- **E-commerce cash** = captures − processed refunds.
- **Ledger signs:** normal-balance sign at account level. At type level, asset/expense = debit − credit and the other types = credit − debit.
- **Budget variance** = actual − budget. Revenue above budget is favourable, expense above budget is unfavourable, and |v| < 0.005 is `on_budget`.
- **AR outstanding at D** uses allocations, credit notes and write-offs dated on or before D. The recorded status is never used.
- **Settlement** happens when cumulative allocations plus credit notes reach the invoice amount.
- **Precision:** all balance and duplicate tests use cent precision.

## Fiscal and FX policy

Fiscal years are labelled by the calendar year in which they end:
- Retail starts in February: FY2024 = 2023-02-01..2024-01-31.
- The GL starts in April: FY2025 = 2024-04-01..2025-03-31.
- E-commerce and AR use calendar years.

Data spans 2022–2025, so every database covers at least three years.

FX rules:
- Retail uses the rate dated on the transaction date. Weekend rows repeat Friday's rate, and GBP converts at 1 without a rate row.
- A missing rate means the transaction is excluded and reported. It is never converted at 0. The as-of fallback is applied only when an intent requests it.
- E-commerce uses monthly average rates.
- AR has no FX table, so totals are always per currency.

## Edge and quality fixtures

Each database has `clean_a`, `clean_b` (different seed, size and mix), `edge` and `quality` (FKs not enforced).

Edge fixtures cover:
- The leap day, fiscal-year boundaries and month-ends.
- FX gaps, and USD before the first rate.
- Top-N ties, and a return of a cancelled sale.
- A 0.1 + 0.2 vs 0.3 journal, 33.33/33.33/33.34 splits, and a journal one cent out of balance.
- Double, partial and late reversals.
- Ageing at every bucket boundary (0/1/30/31/60/61/90/91 days).
- Cash applied after the as-at date, and write-offs either side of it.
- An overpayment, and one receipt covering two invoices.
- DSO = NULL when there are no sales.
- A duplicate receipt beside a legitimate one for the same amount.

Quality fixtures carry:
- Dirty codes, impossible dates, `1,250.00` amounts and NULLs.
- Orphans, duplicate captures and duplicate journals.
- Two-sided lines, and postings to header or unknown accounts.
- Wrong statuses.

Validation templates use clean fixtures as negative controls (empty answer) and edge/quality fixtures as positive controls.

## Templates and counts

| DB | Families | Templates |
|---|---|---|
| retail_pos | 105 | net sales by dimension, net sales GBP via FX, as-of FX fallback, gross margin %, fiscal YoY, top-N (ordered, tie-break), basket/AOV, returns rate, first-purchase cohorts, dimension × fiscal-quarter pivot, 4-table detail join, date windows, missing-rate report, feed code cleaning, feed typed loading |
| ecommerce_orders | 57 | merchandise revenue, monthly AOV in EUR, order–cash reconciliation, lead time, processor fee rate, top customers (ordered), duplicate captures, currency cleaning, completeness profiling, channel × quarter pivot, status windows |
| gl_accounting | 62 | trial balance, journal balance validation, posting controls, budget vs actual, P&L by period, reversal reconciliation, expense quarter pivot, period-close controls, duplicate journals, text account-range filter, accounting equation |
| receivables | 58 | ageing as-of, customer ageing pivot, DSO, overdue, cash application, credit-limit exposure (incl. ordered top-5), integrity checks, days to pay (incl. ordered top-5), remittance validation, code cleaning, typed load, duplicate receipts, allocation join, due-date windows |

Records (SQL + Python):

| Breakdown | Counts |
|---|---|
| Category | calculation 596, aggregation 484, validation 294, filtering 190, reshaping 140, reconciliation 120, cleaning 74, joining 72, loading 48 |
| Difficulty | intermediate 1,060, advanced 700, basic 258 |
| Style | formal 564, business_terminology 366, abbreviated 348, conversational 336, compound 310, ambiguous 94 |

Each family has 3–4 variants and runs on 3 fixtures. All ambiguous variants are `resolved_by_context`, with the resolving fact in `business_context`.

## v1 defects and fixes

| v1 defect | v2 fix |
|---|---|
| 28 templates, 73% duplicates | 51 parameterised templates with distinct oracle outputs on three fixtures |
| All-TEXT, no keys | Typed PK/FK schemas with units, CHECKs and additivity; text kept only in deliberate raw-feed tables |
| One year | 3–4 years, fiscal-calendar-aware YoY, pivots and P&L |
| No paraphrases | Formal plus 2–3 seeded styles per family |
| Naive net sales | Gross, discount, return, tax and cancellation rules |
| Mixed-currency sums | Dated or monthly FX; missing rates excluded and reported; AR per currency |
| No journal model | Full double-entry GL with controls, reversals, budgets and close |
| SUM of non-additive measures | Prices, rates, costs and limits flagged non-additive; ratios built from additive parts |
| Trivial null checks | Ordered multi-rule validation with negative and positive controls |
| No expected outputs | An independent Python oracle per family and fixture, gated against both references; helpers unit-tested with hand-derived examples |
