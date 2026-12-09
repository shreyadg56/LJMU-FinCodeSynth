# Appendix B – Dataset description and validated sample records (FinCodeSynth curated v2.0)

Six records from the frozen corpus `data/curated/v2.0/` (content SHA-256 `92e475e8…e53b`). All are internal records
(FinCodeSynth synthetic v2, MIT; paired benchmark derived from UCI Online Retail II, CC BY 4.0, and SEC Financial
Statement Data Sets, US public domain), so they can be quoted in full. No external benchmark record is reproduced here
(FINCH is not redistributable; `THIRD_PARTY_NOTICES.md`); `docs/phase1/METHODOLOGY.md` §11.2 illustrates the FINCH
repair on a structurally identical query written for that document.

Every record shown passed all thirteen 1E gates (`curation.gates` all `pass`): its reference was re-executed on every
listed fixture and matched the stored independent-oracle output. Records can be loaded with
`fincode_synth.curation.load.iter_curated()` and inspected in `notebooks/02_curated_dataset_eda.ipynb`.

**What the model sees and what is hidden.** `fincode_synth.common.records.model_input()` returns exactly
`intent.text`, `schema` (tables, typed columns with descriptions, units, additivity, keys, joins and
`business_context`), `language` and `dialect`. Everything else – `reference`, `tests`, `contract`, `validation`,
`compare_rules`, `keys`, `lineage`, `curation`, and the `intent.canonical` form – is hidden (DESIGN.md §6). Below,
schemas are shown in a compact rendering (`column TYPE [keys] unit additivity -- description`); the model receives
the full canonical JSON. Expected outputs are truncated to four rows; floats are shown as stored.

| # | Task id | Role in the corpus | File |
|---|---|---|---|
| B.1 | `FCS2-SYN-ACCOUNTING-GLAC0001-01-SQL` | synthetic SQL, `finance_sql.train` | `data/curated/v2.0/finance/train.jsonl.gz` |
| B.2 | `FCS2-SYN-ACCOUNTING-GLAC0001-01-PY` | its Pandas twin, `finance_python.train` | same |
| B.3 | `FCS2-SYN-ACCOUNTING-ARAP0056-01-SQL` | unseen-schema test record | `data/curated/v2.0/eval/unseen_schema.jsonl.gz` |
| B.4 | `FCS2-UCI-RETAIL-0028-01-PY` | paired real-world (UCI), Pandas | `data/curated/v2.0/eval/paired_real_world.jsonl.gz` |
| B.5 | `FCS2-SEC-CORPORATE_REPORTING-FSDS0012-01-SQL` | paired real-world (SEC), SQL | same |
| B.6 | `FCS2-SYN-RISK-CRSK0017-03-SQL` | ambiguous variant, `in_distribution` + `paraphrase` | `data/curated/v2.0/eval/in_distribution.jsonl.gz` |

---

## B.1 Synthetic SQL record – trial balance (`FCS2-SYN-ACCOUNTING-GLAC0001-01-SQL`)

Metadata: domain `accounting`, task_type `trial_balance_account`, category `aggregation`, difficulty `intermediate`,
template `syn.gl_accounting.trial_balance`, generator `fincode_synth.synthetic_v2` 2.0.0 (module
`domains.gl_accounting`, seed 20269859), family `FCS2-SYN-ACCOUNTING-GLAC0001` (4 intent variants × SQL/Pandas, all in
`train`).

**Model input**

```text
language: sql   dialect: sqlite
intent.text: Produce the trial balance as at 2023-03-31: for every account with posted lines dated on or before
  2023-03-31, total debits, total credits and the balance in the account's normal-balance sign (debit - credit for
  normal_balance 'debit', credit - debit for 'credit'). Return account_code, account_name, total_debit,
  total_credit, balance.
schema (db gl_accounting; 3 tables; 8,385 characters of schema JSON):
  journal_headers: Journal headers.
    journal_id TEXT [PK] identifier -- Journal identifier
    period_id TEXT [FK->fiscal_periods.period_id] identifier -- Accounting period the journal is posted to
    posting_date TEXT attribute -- Accounting (posting) date
    entry_date TEXT attribute -- Date the journal was keyed/approved in the system
    source TEXT attribute in [manual, system, adjustment, reversal] -- Origin of the journal
    category TEXT attribute in [opening, sales_invoice, …, other] (20 values) -- Business category of the journal
    status TEXT attribute in [posted, parked] -- posted (in the ledger) or parked (draft, not in balances)
    reference TEXT attribute -- External document reference (invoice, receipt, payroll run); may be NULL
    description TEXT attribute -- Narrative
    reversal_of TEXT [FK->journal_headers.journal_id] identifier -- For reversal journals: the journal being reversed
  journal_lines: Journal lines: exactly one of debit_amount / credit_amount is positive.
    journal_id TEXT [PK, FK->journal_headers.journal_id] identifier -- Journal
    line_no INTEGER [PK] identifier -- Line number
    account_code TEXT [FK->chart_of_accounts.account_code] attribute -- Account (TEXT)
    cost_centre_code TEXT [FK->cost_centres.cost_centre_code] identifier -- Cost centre; NULL on most balance-sheet lines
    debit_amount REAL unit=GBP additive -- Debit in GBP (>= 0; 0 when the line is a credit)
    credit_amount REAL unit=GBP additive -- Credit in GBP (>= 0; 0 when the line is a debit)
    line_memo TEXT attribute -- Line narrative
  chart_of_accounts: Chart of accounts.
    account_code TEXT [PK] identifier -- Account code (TEXT identifier, never numeric)
    account_name TEXT attribute -- Account name
    account_type TEXT attribute in [asset, liability, equity, revenue, expense] -- Account type
    normal_balance TEXT attribute in [debit, credit] -- Side on which the account normally carries its balance
      (contra accounts are opposite to their type)
    parent_account_code TEXT [FK->chart_of_accounts.account_code] identifier -- Roll-up header account
    is_postable INTEGER attribute -- False for header (roll-up) accounts that must not receive lines
    statement TEXT attribute in [balance_sheet, income_statement] -- Financial statement
    pl_line TEXT attribute in [revenue, cost_of_sales, operating_expense, finance_cost] -- Income-statement line
  joins: journal_headers.reversal_of -> journal_headers.journal_id; journal_lines.journal_id -> journal_headers.journal_id;
         journal_lines.account_code -> chart_of_accounts.account_code;
         chart_of_accounts.parent_account_code -> chart_of_accounts.account_code (all many_to_one)
  business_context: reporting_currency GBP; functional_currency "GBP (single-currency ledger)"; fiscal_year_start_month 4;
    fiscal_year_label "calendar year in which the fiscal year ends (FY2025 = 2024-04-01 to 2025-03-31); P01 = April";
    closing_policy "no year-end closing entries; income-statement balances accumulate since 2022-04-01";
    sign_convention "account level: normal_balance side positive; …"; data_window 2022-04-01 to 2025-03-31;
    extraction_date 2025-04-15; as_of_date 2023-04-10; rule_ids [ACC-003, ACC-005, ACC-012, ACC-004]
```

**Hidden: reference**

```sql
SELECT a.account_code, a.account_name, SUM(l.debit_amount) AS total_debit, SUM(l.credit_amount) AS total_credit,
       CASE WHEN a.normal_balance = 'debit' THEN SUM(l.debit_amount) - SUM(l.credit_amount)
            ELSE SUM(l.credit_amount) - SUM(l.debit_amount) END AS balance
FROM journal_lines l
JOIN journal_headers h ON h.journal_id = l.journal_id
JOIN chart_of_accounts a ON a.account_code = l.account_code
WHERE h.status = 'posted' AND h.posting_date <= '2023-03-31'
GROUP BY a.account_code, a.account_name, a.normal_balance
```

**Hidden: tests, contract, validation**

* `contract`: output_grain `[account_code]`; measures total_debit, total_credit, balance; units GBP; order not significant.
* `tests` (3, all `independent_oracle`): `gl_accounting__clean_a` (24 rows), `gl_accounting__clean_b` (24 rows),
  `gl_accounting__edge` (24 rows). Expected on `gl_accounting__clean_a` (first 4 of 24 rows):

| account_code | account_name | total_debit | total_credit | balance |
|---|---|---|---|---|
| 1010 | Cash at bank | 3876484.409999999 | 3189586.53 | 686897.88 |
| 1100 | Trade receivables | 4235007.069999998 | 3635468.7999999984 | 599538.2699999997 |
| 1200 | Inventory | 1985975.3799999997 | 1890099.9899999998 | 95875.39000000019 |
| 1500 | Plant and equipment | 643780.91 | 0.0 | 643780.91 |

* `validation.fixture_results`: match on all three fixtures; `curation.gates`: all thirteen `pass`;
  `curation.source_eval_tags`: `financial_edge_case` (the family also runs on the edge fixture).

## B.2 Its Pandas twin (`FCS2-SYN-ACCOUNTING-GLAC0001-01-PY`)

Model input identical to B.1 except `language: python`, `dialect: pandas` (tables are bound as DataFrames named after
the tables; the program's answer is the variable `result`, DESIGN.md §5.2).

```python
h = journal_headers[(journal_headers['status'] == 'posted') & (journal_headers['posting_date'] <= '2023-03-31')]
l = journal_lines.merge(h, on='journal_id').merge(chart_of_accounts, on='account_code')
g = l.groupby(['account_code', 'account_name', 'normal_balance'], as_index=False)[['debit_amount', 'credit_amount']].sum()
net = g['debit_amount'] - g['credit_amount']
g['balance'] = net.where(g['normal_balance'] == 'debit', -net)
result = g[['account_code', 'account_name', 'debit_amount', 'credit_amount', 'balance']]
```

The tests and expected outputs are the same as for B.1 (column names are ignored by the comparison, column order
is significant – DESIGN.md §5.4). Both twins carry the same `group_id`, so they can never fall into different
partitions. Operation counts by the Phase 1F counter (`fincode_synth.eda.complexity`): SQL 11 (join 2, where 1,
group_by 1, case 1, aggregate 6); Pandas 6 (mask 1, merge 2, groupby 1, sum 1, where 1) – both multi-operation.

## B.3 Unseen-schema record (`FCS2-SYN-ACCOUNTING-ARAP0056-01-SQL`)

The `receivables` database never occurs in any training or validation pool (`reports/phase1e/Curation_Report.md` §5;
0 shared databases in `reports/phase1f/tables/schema_by_group.csv`). Domain `accounting`, task_type
`date_window_filter`, category `filtering`, difficulty `basic`, slices `unseen_schema`, `financial_edge_case`.

**Model input**

```text
intent.text: List invoices (not written off) falling due between 2024-02-27 and 2024-03-02 inclusive. Return
  invoice_id, customer_id, currency_code, due_date, invoice_amount.
schema (db receivables; 3,476 characters of schema JSON):
  invoices: Customer invoices.
    invoice_id TEXT [PK] identifier -- Invoice number
    customer_id TEXT [FK->customers.customer_id] identifier -- Billed customer
    issue_date TEXT attribute -- Invoice date
    due_date TEXT attribute -- Due date (issue_date + payment terms)
    currency_code TEXT attribute -- Invoice currency (= customer's billing currency)
    net_amount REAL unit=invoice currency additive -- Net amount before tax
    tax_amount REAL unit=invoice currency additive -- Sales tax / VAT
    invoice_amount REAL unit=invoice currency additive -- Gross amount receivable = net + tax
    status TEXT attribute in [open, partially_paid, paid, written_off] -- Recorded status snapshot at the extraction date
    written_off_on TEXT attribute -- Date the remaining balance was written off; NULL if not written off
    po_number TEXT attribute -- Customer purchase-order reference
  business_context: currency_policy "document currency only (GBP, EUR, USD); no FX conversion; never sum across
    currencies"; status_column "recorded status is a snapshot at the extraction date; as-at balances use dated
    allocations, credit notes and write-offs"; ageing_buckets; data_window 2023-01-01 to 2025-06-30;
    extraction_date 2025-06-30; rule_ids [AR-011]
```

**Hidden**: reference

```sql
SELECT invoice_id, customer_id, currency_code, due_date, invoice_amount
FROM invoices
WHERE due_date BETWEEN '2024-02-27' AND '2024-03-02' AND written_off_on IS NULL
```

Tests (3, `independent_oracle`): `receivables__clean_a` (12 rows), `receivables__clean_b`, `receivables__edge`.
The window spans the 2024 leap day; the edge fixture contains invoices due on 2024-02-29 and 2024-03-01. Expected on
`receivables__edge` (all 4 rows): `INV-2024-00012, CU0014, GBP, 2024-03-01, 10817.69`;
`INV-E-0001, CUE001, GBP, 2024-02-29, 1200.0`; `INV-E-0002, CUE001, GBP, 2024-03-01, 800.0`;
`INV-E-0012, CUE002, EUR, 2024-03-02, 595.0`.

## B.4 Paired real-world record, UCI Online Retail II (`FCS2-UCI-RETAIL-0028-01-PY`)

Evaluation only (`eval.paired_real_world`, also `financial_edge_case`). Source block: UCI Online Retail II, CC BY 4.0,
`data_origin: derived`, `source_version: hf-mirror:michaelmallari/online-retail-ii@433602ba…`, citation Chen (2012)
doi:10.24432/C5CG6D. Domain `retail`, task_type `cancellation_summary`, difficulty `basic`.

**Model input**

```text
language: python   dialect: pandas
intent.text: Cancellation invoices are those whose number starts with 'C'. By month (YYYY-MM), report the number of
  distinct cancellation invoices, the number of cancellation lines and the total cancelled value (quantity x price,
  negative). Include every stock code on those invoices. Return columns: month, cancellation_invoices,
  cancellation_lines, cancelled_value.
schema (db uci_retail; 5,779 characters of schema JSON), table transactions: "UCI Online Retail II invoice lines as
  published (one row per invoice line; values unaltered). line value = quantity * price in GBP. The later sheet's
  duplicate copy of 2010-12-01..09 has been removed (UCI-002)."
    line_id INTEGER [PK] identifier -- Surrogate line key added by FinCodeSynth (the 1B workbook line number)
    invoice TEXT identifier -- Invoice number as published: 6 digits; prefix 'C' = cancellation (credit note),
      'A' = bad-debt adjustment
    stock_code TEXT [FK->stock_code_types.stock_code] attribute -- Item code as published, byte for byte …
    description TEXT attribute -- Item name as published - not trimmed …
    quantity INTEGER unit=units additive -- Units on the line; negative on cancellation lines and on stock adjustments
    invoice_date TEXT attribute -- Invoice date and time, UK local time, minute resolution
    price REAL unit=GBP non_additive -- Unit price in GBP; 0 on free/unpriced lines; negative only on bad-debt adjustments
    customer_id INTEGER identifier -- Pseudonymous 5-digit customer number; NULL when not recorded (never imputed)
    country TEXT attribute -- Customer country as published (EIRE, RSA, Unspecified, European Community kept as-is)
  business_context: reporting_currency GBP; line_classes "first match wins: 'A' invoice -> bad_debt_adjustment;
    'C' invoice -> return (product code) or non_product_reversal; …"; revenue_basis; customer_policy;
    duplicate_policy; order_definition; country_policy; calendar; data_scope; rule_ids [UCI-001, UCI-003, UCI-017];
    definitions {"UCI-001": "line value: Line value (GBP) = quantity x price …",
                 "UCI-003": "cancellation: An invoice whose number starts with 'C' is a cancellation (credit note) …",
                 "UCI-017": "date bucketing: Line-level measures use the line's invoice_date: month 'YYYY-MM' …"}
```

Every UCI record carries the full text of each business rule it cites in `business_context.definitions`, as SEC
records do (added after the independent review, finding M2), so a paraphrase that says "the usual way" is resolvable
from the model input alone.

**Hidden**: reference

```python
c = transactions[transactions['invoice'].str.startswith('C')].copy()
c['value'] = c['quantity'] * c['price']
c['month'] = c['invoice_date'].dt.strftime('%Y-%m')
result = c.groupby('month', as_index=False).agg(cancellation_invoices=('invoice', 'nunique'),
                                               cancellation_lines=('line_id', 'count'),
                                               cancelled_value=('value', 'sum'))
```

Tests (3, `independent_oracle`): `uci_retail__real_2010q4` (3 rows), `uci_retail__real_2011h1_sample` (6 rows),
`uci_retail__edge`. Expected on `uci_retail__real_2010q4`:

| month | cancellation_invoices | cancellation_lines | cancelled_value |
|---|---|---|---|
| 2010-10 | 476 | 1041 | -81389.68999999945 |
| 2010-11 | 576 | 1194 | -47617.8399999999 |
| 2010-12 | 326 | 728 | -74789.11999999965 |

## B.5 Paired real-world record, SEC Financial Statement Data Sets (`FCS2-SEC-CORPORATE_REPORTING-FSDS0012-01-SQL`)

Evaluation only (`eval.paired_real_world`, `financial_edge_case`). Source block: SEC Financial Statement Data Sets
(DERA), public domain, `data_origin: derived`, `source_version: FSDS 2021q1..2025q1 (13 quarterly zips); manifest zip
sha256 digest acce4bb1e8c4f11f`. Template `paired.sec_fsds.net_margin`, task_type `profitability_ratio`, difficulty
`intermediate`.

**Model input**

```text
intent.text: For every company with an annual filing for FY2023, report revenue (first available of Revenues,
  RevenueFromContractWithCustomerExcludingAssessedTax, RevenueFromContractWithCustomerIncludingAssessedTax,
  SalesRevenueNet), net income (NetIncomeLoss) and net_margin = net income / revenue (NULL when either is missing or
  revenue is 0). Use annual filings only (form 10-K or 10-K/A with fp 'FY') and consolidated USD facts (coreg and
  segments empty, uom 'USD') for the current period (ddate equal to the filing period; qtrs 4 for flows, 0 for
  balances); identical duplicate facts count once, conflicting duplicates are ignored, and when a fiscal year has
  several filings each tag is taken from the latest-filed one (ties: highest adsh). Return ticker, revenue,
  net_income, net_margin.
schema (db sec_fsds; 9,750 characters of schema JSON):
  facts: Numeric XBRL facts (FSDS num.txt subset): one row per reported value.
    fact_id INTEGER [PK]; adsh TEXT [FK->submissions.adsh]; tag TEXT [FK->tags.tag]; ddate TEXT -- end date of the
    fact's period; < period for comparatives; qtrs INTEGER unit=quarters -- 0 = instant, 4 = annual flow;
    uom TEXT; coreg TEXT -- NULL = the consolidated filer; segments TEXT -- NULL = consolidated total;
    value REAL unit=USD semi_additive
  submissions: One row per EDGAR filing (FSDS sub.txt subset).
    adsh TEXT [PK]; cik INTEGER [FK->companies.cik]; form TEXT in [10-K, 10-K/A, 10-Q]; fp TEXT in [FY, Q1, Q2, Q3];
    fy INTEGER -- fiscal year as declared by the filer (see SEC-FY-01); period; fye; filed; is_amendment
  companies: cik INTEGER [PK]; ticker; name; sector; fye
  business_context: fiscal_year "FY2023 (the fiscal year under review)"; reporting_currency USD;
    definitions of SEC-ANN-01, SEC-FY-01, SEC-AMD-01, SEC-CONS-01, SEC-USD-01, SEC-DUP-01, SEC-REV-01, SEC-MET-01,
    SEC-NM-01 (full rule text)
```

**Hidden**: reference – 1,733 characters, 25 operations by the Phase 1F counter (5 CTEs, 6 joins, 2 window
functions, …). It implements the resolution chain that the SQL and Pandas references of every SEC family share
(tag map → eligible facts → de-duplicate with `MIN = MAX` → latest filed → precedence rank;
`reports/phase1d/sec_financials_notes.md`):

```sql
WITH tag_map(metric, tag, priority, qtrs) AS (VALUES ('revenue', 'Revenues', 1, 4), …, ('net_income', 'NetIncomeLoss', 1, 4)),
eligible AS (SELECT s.cik, s.fy, s.filed, s.adsh, f.tag, f.value FROM facts f JOIN submissions s ON s.adsh = f.adsh
             JOIN tag_map t ON t.tag = f.tag AND t.qtrs = f.qtrs
             WHERE s.form IN ('10-K', '10-K/A') AND s.fp = 'FY' AND f.uom = 'USD' AND f.coreg IS NULL
               AND f.segments IS NULL AND f.ddate = s.period),
deduped AS (SELECT cik, fy, filed, adsh, tag, MIN(value) AS value FROM eligible
            GROUP BY cik, fy, filed, adsh, tag HAVING MIN(value) = MAX(value)),
latest AS (SELECT cik, fy, tag, value, ROW_NUMBER() OVER (PARTITION BY cik, fy, tag ORDER BY filed DESC, adsh DESC) AS rn FROM deduped),
mv AS (…ROW_NUMBER() OVER (PARTITION BY l.cik, l.fy, t.metric ORDER BY t.priority) AS pn … WHERE pn = 1),
filers AS (SELECT DISTINCT cik FROM submissions WHERE form IN ('10-K', '10-K/A') AND fp = 'FY' AND fy = 2023)
SELECT c.ticker, r.value AS revenue, n.value AS net_income,
       CASE WHEN r.value <> 0 THEN n.value * 1.0 / r.value END AS net_margin
FROM filers p JOIN companies c ON c.cik = p.cik
LEFT JOIN mv r ON r.cik = p.cik AND r.fy = 2023 AND r.metric = 'revenue'
LEFT JOIN mv n ON n.cik = p.cik AND n.fy = 2023 AND n.metric = 'net_income'
WHERE 1 = 1
```

(abridged with `…`; the full text is in the record.) Tests (3, `independent_oracle`): `sec_fsds__real_all` (28 rows),
`sec_fsds__real_subset` (14 rows), `sec_fsds__edge` (6 rows, fictitious companies). Expected on `sec_fsds__edge`
(first 4 of 6 rows):

| ticker | revenue | net_income | net_margin |
|---|---|---|---|
| ALDR | 1250000000.0 | 95000000.0 | 0.076 |
| BRCH | 6100000000.0 | 370000000.0 | 0.060655737704918035 |
| CEDR | 500000000.0 | 115000000.0 | 0.23 |
| DGWD | 12000000.0 | -70000000.0 | -5.833333333333333 |

ALDR's revenue of 1,250 (millions) comes from its FY2023 10-K/A, which raised the original 1,210
(`reports/phase1d/sec_financials_notes.md`), so a program that ignores amendments fails this test.

## B.6 Ambiguous variant resolved by context (`FCS2-SYN-RISK-CRSK0017-03-SQL`)

Family `FCS2-SYN-RISK-CRSK0017` (template `syn.credit_risk.npl_ratio`), `eval.in_distribution` and `view.paraphrase`;
`intent.style = ambiguous`, `intent.ambiguity_status = resolved_by_context`.

**Model input**

```text
intent.text: Give me the NPL ratio for the whole book at the reporting date: npl_balance, total_balance, npl_ratio.
schema (db credit_risk; 2,214 characters of schema JSON):
  loan_snapshots: Quarter-end loan state; closed loans appear at the first quarter-end after closure only.
    loan_id TEXT [PK, FK->loans.loan_id] identifier -- loan
    reporting_date TEXT [PK] attribute -- quarter-end reporting date
    outstanding_balance REAL unit=GBP semi_additive -- principal outstanding at the reporting date
    days_past_due INTEGER unit=days non_additive -- DPD at the reporting date (RSK-DPD-01)
    status TEXT attribute in [current, past_due, default, closed] -- status at the reporting date derived from DPD
      and balance (RSK-STAT-01)
  business_context: as_of_date 2025-12-31; reporting_currency GBP;
    npl_threshold "non-performing = open loan with days_past_due > 90; ratio of balance sums over open (non-closed) loans";
    definitions["NPL ratio"] "Non-performing = DPD > 90 at the reporting date. NPL ratio = sum(outstanding_balance of
      non-performing loans) / sum(outstanding_balance of all open loans) within the group, computed from summed
      balances, never by averaging ratios.";
    reporting_dates "quarter-ends 2023-03-31 to 2025-12-31"; ecl_disclaimer; rule_ids [RSK-NPL-01, RSK-DPD-01]
```

**Hidden**: `intent.canonical` (the formal text of variant `-01`, quoted in `docs/phase1/METHODOLOGY.md` §11.4) and the
reference shared by all variants of the family:

```sql
SELECT SUM(CASE WHEN x.days_past_due > 90 THEN x.outstanding_balance ELSE 0 END) AS npl_balance,
       SUM(x.outstanding_balance) AS total_balance,
       SUM(CASE WHEN x.days_past_due > 90 THEN x.outstanding_balance ELSE 0 END) * 1.0 / SUM(x.outstanding_balance) AS npl_ratio
FROM loan_snapshots x
WHERE x.reporting_date = '2025-12-31' AND x.status <> 'closed'
```

Tests (3, `independent_oracle`), one row each:

| fixture | npl_balance | total_balance | npl_ratio |
|---|---|---|---|
| credit_risk__clean_a | 4233482.26 | 192738168.24000004 | 0.021964939786749522 |
| credit_risk__clean_b | 5594854.16 | 188570646.47 | 0.029669804207252872 |
| credit_risk__edge | 112562833.72 | 161811965.53000003 | 0.6956397405550999 |

The "reporting date", the meaning of "NPL" and the ratio-of-sums rule are all stated in `business_context`, so the
ambiguous wording still has one correct answer. The independent review listed 82 records whose output labels or
deciding rule were missing from the model input (`reports/phase1_review/intent_label_gaps.csv`; this record was not
among them). They were fixed before the re-freeze (together with 10 more found by the new `label_grounding` gate), and the gate
now rejects any such record.

---

### Dataset description summary (for Appendix B's opening paragraph)

26,573 curated records: 21,854 SQL and 4,719 Python/Pandas; 17,490 financial (domain ≠ general); train 20,182,
validation 1,980, test 4,411; 5,932 internal records with independent-oracle expected outputs; 7 evaluation slices
and views (`reports/phase1f/eda_statistics.json`, `composition`). Full description: `docs/phase1/DATASET_CARD_v2.md`;
per-source provenance: `docs/phase1/DATASET_MANIFEST.md`.
