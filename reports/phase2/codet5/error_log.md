# Observed error log (actual predictions, shared test set)

Likely causes are assigned by a transparent heuristic (`codet5_analysis.likely_cause`) and must be confirmed by the author. Each case shows the request and schema the model saw, the generated code, and the expected vs actual output per fixture.

## 1. FCS2-SYN-TRADING-TRSY0016-02-PY (python, F-basic) – gross_vs_net_margin

* failure category: `mismatch:column_count`; likely cause: margin or revenue basis (gross vs net) differs from the request; slices: financial_edge_case;in_distribution;paraphrase
* schema tables: trades, instruments, fx_rates

Prompt (model input):

```text
python: net notional USD by currency; live trades (max version, not cancelled), trade_date 2025-04-01..2025-06-30; qty·px·price_multiplier·usd_rate(as-of trade_date; USD=1). Cols: currency, trade_count, net_notional_usd. || tables: trades(trade_id, version, status, event_date, trade_date, settlement_date, instrument_id, desk_id, counterparty_id, side, quantity, price) | instruments(instrument_id, instrument_name, asset_class, currency, issuer, price_multiplier, settlement_lag_days, listing_date, maturity_date) | fx_rates(rate_date, currency, usd_rate)
```

Generated code:

```python
import numpy as np
latest = trades.sort_values(['trade_id', 'version']).drop_duplicates('trade_id', keep='last')
live = latest[(latest['status'] != 'cancelled')
              & latest['trade_date'].between(pd.Timestamp('2025-04-01'), pd.Timestamp('2025-06-30'))]
live = live.merge(instruments[['instrument_id', 'asset_class', 'currency', 'price_multiplier']], on='instrument_id')
live = pd.merge_asof(live.sort_values('trade_date'), fx_rates.sort_values('rate_date'),
                     left_on='trade_date', right_on='rate_date', by='currency', direction='backward')
live.loc[live['currency'] == 'USD', 'usd_rate'] = 1.0
live['signed_qty'] = np.where(live['side'] == 'BUY', live['quantity'], -live['quantity']) * live['price_multiplier']
result = live.groupby('currency', as_index=False)
```

* fixture `treasury_trading__clean_a` → `mismatch:column_count` 1 columns predicted, 3 expected
  * expected: `{"columns": ["currency", "trade_count", "net_notional_usd"], "rows": [["EUR", 27, 10673860.114159474], ["GBP", 12, 15951297.619187849], ["JPY", 17, -1181316.3668518336]], "total_rows": 4}`
  * actual: `{"columns": ["value"], "rows": [["<pandas.api.typing.DataFrameGroupBy object at 0x10b25fee0>"]], "total_rows": 1}`
* fixture `treasury_trading__clean_b` → `mismatch:column_count` 1 columns predicted, 3 expected
  * expected: `{"columns": ["currency", "trade_count", "net_notional_usd"], "rows": [["EUR", 23, -11286352.1313214], ["GBP", 17, 25328243.875605967], ["JPY", 12, -396341.06767650926]], "total_rows": 4}`
  * actual: `{"columns": ["value"], "rows": [["<pandas.api.typing.DataFrameGroupBy object at 0x10b25fee0>"]], "total_rows": 1}`
* fixture `treasury_trading__edge` → `mismatch:column_count` 1 columns predicted, 3 expected
  * expected: `{"columns": ["currency", "trade_count", "net_notional_usd"], "rows": [["EUR", 5, -210528.42677852092], ["GBP", 6, 4643348.253275551], ["JPY", 2, 622752.662049309]], "total_rows": 4}`
  * actual: `{"columns": ["value"], "rows": [["<pandas.api.typing.DataFrameGroupBy object at 0x10b25fee0>"]], "total_rows": 1}`

## 2. FCS2-UCI-RETAIL-0008-01-PY (python, F-basic) – gross_vs_net_margin

* failure category: `mismatch:row_count`; likely cause: margin or revenue basis (gross vs net) differs from the request; slices: paired_real_world
* schema tables: transactions, stock_code_types

Prompt (model input):

```text
python: Report net product sales (sale lines plus product returns, GBP) by country for all countries, using country as published. Keep only countries whose net product sales, rounded to 2 dp, exceed 2,000 GBP. Return columns: country, net_product_sales. || tables: transactions(line_id, invoice, stock_code, description, quantity, invoice_date, price, customer_id, country) | stock_code_types(stock_code, code_type, is_product)
```

Generated code:

```python
import numpy as np
t = transactions[(transactions['line_id'] == 'sale') & (transactions['invoice_date'] >= pd.Timestamp('2024-12-31'))]
t = t.merge(stock_code_types[['stock_code', 'code_type']], on='stock_code')
t = t[t['country'] == 'GBP']
t = t.merge(stock_code_types[['stock_code', 'code_type']], on='stock_code')
t['net_product_sales'] = np.where(t['quantity'] * 100.0, t['price'], -t['quantity'])
result = t.groupby('country', as_index=False)['net_product_sales'].sum()

```

* fixture `uci_retail__real_2010q4` → `mismatch:row_count` 0 rows predicted, 21 expected
  * expected: `{"columns": ["country", "net_product_sales"], "rows": [["Australia", 22182.06999999999], ["Austria", 3607.04], ["Belgium", 7497.909999999992]], "total_rows": 21}`
  * actual: `{"columns": ["country", "net_product_sales"], "rows": [], "total_rows": 0}`
* fixture `uci_retail__real_2011h1_sample` → `mismatch:row_count` 0 rows predicted, 18 expected
  * expected: `{"columns": ["country", "net_product_sales"], "rows": [["Australia", 78666.89999999995], ["Belgium", 4601.729999999999], ["Cyprus", 3780.6200000000003]], "total_rows": 18}`
  * actual: `{"columns": ["country", "net_product_sales"], "rows": [], "total_rows": 0}`

## 3. FCS2-UCI-RETAIL-0010-04-PY (python, F-basic) – gross_vs_net_margin

* failure category: `mismatch:column_count`; likely cause: margin or revenue basis (gross vs net) differs from the request; slices: financial_edge_case;paired_real_world
* schema tables: transactions, stock_code_types

Prompt (model input):

```text
python: Who are our best-selling 5 products by net sales for all countries? Rank them using the house ranking rule. Columns: stock_code, net_units, net_product_sales. || tables: transactions(line_id, invoice, stock_code, description, quantity, invoice_date, price, customer_id, country) | stock_code_types(stock_code, code_type, is_product)
```

Generated code:

```python
import numpy as np
t = transactions[(transactions['invoice_date'] >= '2024-03-31') & (transactions['invoice_date'] <= '2024-03-31')]
t = t.merge(stock_code_types[['stock_code', 'code_type']], on='stock_code')
t = t[t['country'] == 'house_rank']
t = t.merge(stock_code_types[['stock_code', 'code_type']], on='stock_code')
t['net_units'] = np.where(t['quantity'] * 100.0, t['price'], -t['price'])
result = t.groupby('stock_code', as_index=False)['net_units'].sum()

```

* fixture `uci_retail__real_2010q4` → `mismatch:column_count` 2 columns predicted, 3 expected
  * expected: `{"columns": ["stock_code", "net_units", "net_product_sales"], "rows": [["22423", 5907, 75819.35], ["22086", 12671, 45956.53], ["84347", 10054, 41054.93]], "total_rows": 5}`
  * actual: `{"columns": ["stock_code", "net_units"], "rows": [], "total_rows": 0}`
* fixture `uci_retail__real_2011h1_sample` → `mismatch:column_count` 2 columns predicted, 3 expected
  * expected: `{"columns": ["stock_code", "net_units", "net_product_sales"], "rows": [["22423", 2685, 32740.78], ["85123A", 8298, 23442.36], ["47566", 4306, 22842.49]], "total_rows": 5}`
  * actual: `{"columns": ["stock_code", "net_units"], "rows": [], "total_rows": 0}`
* fixture `uci_retail__edge` → `mismatch:column_count` 2 columns predicted, 3 expected
  * expected: `{"columns": ["stock_code", "net_units", "net_product_sales"], "rows": [["85123A", 36, 91.8], ["21232", 54, 62.94], ["84879", 32, 54.08]], "total_rows": 5}`
  * actual: `{"columns": ["stock_code", "net_units"], "rows": [], "total_rows": 0}`

## 4. FCS2-SEC-CORPORATE_REPORTING-FSDS0069-03-SQL (sql, F-basic) – double_counted_join

* failure category: `mismatch:value_mismatch`; likely cause: join fan-out may double-count amounts; slices: paired_real_world
* schema tables: companies

Prompt (model input):

```text
sql: Companies with fye <> '1231'. Cols: ticker, name, fye. || tables: companies(cik, ticker, name, sector, fye)
```

Generated code:

```sql
SELECT t1.name, t1.name, t1.fye FROM companies AS t1 JOIN companies AS t2 ON t1.cik = t2.cik WHERE t2.fye <> '1231'
```

* fixture `sec_fsds__real_all` → `mismatch:value_mismatch` first difference (sorted rows) at row 0, column 0: predicted 'Apple Inc.', expected 'AAPL'
  * expected: `{"columns": ["ticker", "name", "fye"], "rows": [["PG", "The Procter & Gamble Company", "0630"], ["WMT", "Walmart Inc.", "0131"], ["AAPL", "Apple Inc.", "0930"]], "total_rows": 9}`
  * actual: `{"columns": ["name", "name", "fye"], "rows": [["The Procter & Gamble Company", "The Procter & Gamble Company", "0630"], ["Walmart Inc.", "Walmart Inc.", "0131"], ["Apple Inc.", "Apple Inc.", "0930"]], "total_rows": 9}`
* fixture `sec_fsds__real_subset` → `mismatch:value_mismatch` first difference (sorted rows) at row 0, column 0: predicted 'Apple Inc.', expected 'AAPL'
  * expected: `{"columns": ["ticker", "name", "fye"], "rows": [["PG", "The Procter & Gamble Company", "0630"], ["AAPL", "Apple Inc.", "0930"], ["NVDA", "NVIDIA Corp", "0131"]], "total_rows": 5}`
  * actual: `{"columns": ["name", "name", "fye"], "rows": [["The Procter & Gamble Company", "The Procter & Gamble Company", "0630"], ["Apple Inc.", "Apple Inc.", "0930"], ["NVIDIA Corp", "NVIDIA Corp", "0131"]], "total_rows": 5}`

## 5. FCS2-SYN-BANKING-CBNK0063-05-SQL (sql, F-basic) – double_counted_join

* failure category: `mismatch:value_mismatch`; likely cause: join fan-out may double-count amounts; slices: financial_edge_case;in_distribution;paraphrase
* schema tables: balance_snapshots, accounts, fx_rates

Prompt (model input):

```text
sql: Take the 2024-08-31 snapshots, join accounts for currency and product, look up the 2024-08-31 rate into GBP (1.0 for GBP), convert, exclude-and-count accounts without a rate, then group by product: product, total_balance_gbp, excluded_account_count. || tables: balance_snapshots(account_id, snapshot_date, ledger_balance) | accounts(account_id, customer_id, product, currency, open_date, close_date, status) | fx_rates(rate_date, currency, quote_currency, rate)
```

Generated code:

```sql
SELECT a.product, SUM(l.ledger_balance) AS total_balance_gbp,
       SUM(l.ledger_balance) AS excluded_account_count
FROM balance_snapshots l
JOIN accounts a ON a.account_id = l.account_id
JOIN fx_rates l ON l.currency = l.currency
WHERE l.snapshot_date = '2024-08-31'
  AND l.currency = 'GBP'
  AND l.currency = 'GBP'
  AND l.snapshot_date = '2024-08-31'
  AND l.currency = 'GBP'
  GROUP BY a.product

```

* fixture `core_banking__clean_a` → `mismatch:value_mismatch` first difference (sorted rows) at row 0, column 1: predicted 169541516.16, expected 2000772.17812397
  * expected: `{"columns": ["product", "total_balance_gbp", "excluded_account_count"], "rows": [["business_current", 2000772.17812397, 0], ["current_account", 194668.37895850002, 0], ["premium_current", 1712043.0721267804, 0]], "total_rows": 4}`
  * actual: `{"columns": ["product", "total_balance_gbp", "excluded_account_count"], "rows": [["business_current", 169541516.16, 169541516.16], ["current_account", 18958648.32, 18958648.32], ["premium_current", 165472656.0, 165472656.0]], "total_rows": 4}`
* fixture `core_banking__clean_b` → `mismatch:value_mismatch` first difference (sorted rows) at row 0, column 1: predicted 160867100.16, expected 1642962.7502660402
  * expected: `{"columns": ["product", "total_balance_gbp", "excluded_account_count"], "rows": [["business_current", 1642962.7502660402, 0], ["current_account", 20232.463683559996, 0], ["premium_current", 851329.2881206599, 0]], "total_rows": 4}`
  * actual: `{"columns": ["product", "total_balance_gbp", "excluded_account_count"], "rows": [["business_current", 160867100.16, 160867100.16], ["current_account", 1854724.8, 1854724.8], ["premium_current", 75026072.64, 75026072.64]], "total_rows": 4}`
* fixture `core_banking__edge` → `mismatch:null_mismatch` 0 NULL cells predicted, 1 expected
  * expected: `{"columns": ["product", "total_balance_gbp", "excluded_account_count"], "rows": [["business_current", 24216.37313, 0], ["current_account", 29949.72, 0], ["premium_current", null, 1]], "total_rows": 4}`
  * actual: `{"columns": ["product", "total_balance_gbp", "excluded_account_count"], "rows": [["business_current", 3175704.0, 3175704.0], ["current_account", 2875173.12, 2875173.12], ["premium_current", 2721528.0, 2721528.0]], "total_rows": 4}`

## 6. FCS2-SYN-ACCOUNTING-GLAC0028-01-PY (python, F-basic) – grouping_or_grain

* failure category: `mismatch:row_count`; likely cause: output grain or grouping differs from the request; slices: unseen_template
* schema tables: journal_headers, journal_lines, fiscal_periods, chart_of_accounts

Prompt (model input):

```text
python: Prepare the income statement for FY2023 by P&L line from posted journals (periods via journal_headers.period_id): revenue = credit - debit on revenue accounts (returns reduce it), expenses = debit - credit on expense accounts, each P&L line in its natural sign. Return pl_line, amount. || tables: journal_headers(journal_id, period_id, posting_date, entry_date, source, category, status, reference, description, reversal_of) | journal_lines(journal_id, line_no, account_code, cost_centre_code, debit_amount, credit_amount, line_memo) | fiscal_periods(period_id, fiscal_year, period_number, start_date, end_date, status, closed_on) | chart_of_accounts(account_code, account_name, account_type, normal_balance, parent_account_code, is_postable, statement, pl_line)
```

Generated code:

```python
pids = fiscal_periods.loc[(fiscal_periods['fiscal_year'] == 2023), 'period_id']
accts = chart_of_accounts[chart_of_accounts['statement'] == 'revenue'][['account_code', 'account_type', 'pl_line']]
h = journal_headers[(journal_headers['status'] == 'posted') & journal_headers['period_id'].isin(pids)]
l = journal_lines.merge(h[['journal_id']], on='journal_id').merge(accts, on='account_code')
l['amount'] = np.where(l['account_type'] == 'expense', 1, -1) * (l['debit_amount'] - l['credit_amount'])
result = l.groupby('pl_line', as_index=False)['debit_amount'].sum()

```

* fixture `gl_accounting__clean_a` → `mismatch:row_count` 0 rows predicted, 4 expected
  * expected: `{"columns": ["pl_line", "amount"], "rows": [["cost_of_sales", 1897873.3699999999], ["finance_cost", 15325.949999999999], ["operating_expense", 1106500.0799999991]], "total_rows": 4}`
  * actual: `{"columns": ["pl_line", "debit_amount"], "rows": [], "total_rows": 0}`
* fixture `gl_accounting__clean_b` → `mismatch:row_count` 0 rows predicted, 4 expected
  * expected: `{"columns": ["pl_line", "amount"], "rows": [["cost_of_sales", 854211.7199999999], ["finance_cost", 10164.21], ["operating_expense", 469892.84000000014]], "total_rows": 4}`
  * actual: `{"columns": ["pl_line", "debit_amount"], "rows": [], "total_rows": 0}`
* fixture `gl_accounting__edge` → `mismatch:row_count` 0 rows predicted, 4 expected
  * expected: `{"columns": ["pl_line", "amount"], "rows": [["cost_of_sales", 212580.84000000003], ["finance_cost", 6310.090000000001], ["operating_expense", 213997.27000000002]], "total_rows": 4}`
  * actual: `{"columns": ["pl_line", "debit_amount"], "rows": [], "total_rows": 0}`

## 7. FCS2-SYN-ACCOUNTING-GLAC0028-04-PY (python, F-basic) – grouping_or_grain

* failure category: `mismatch:row_count`; likely cause: output grain or grouping differs from the request; slices: paraphrase;unseen_template
* schema tables: journal_headers, journal_lines, fiscal_periods, chart_of_accounts

Prompt (model input):

```text
python: Join posted journal lines to their period and account, keep income-statement accounts in FY2023, convert each line to revenue or expense with the type sign, aggregate by P&L line and derive the totals: pl_line, amount. || tables: journal_headers(journal_id, period_id, posting_date, entry_date, source, category, status, reference, description, reversal_of) | journal_lines(journal_id, line_no, account_code, cost_centre_code, debit_amount, credit_amount, line_memo) | fiscal_periods(period_id, fiscal_year, period_number, start_date, end_date, status, closed_on) | chart_of_accounts(account_code, account_name, account_type, normal_balance, parent_account_code, is_postable, statement, pl_line)
```

Generated code:

```python
pids = fiscal_periods.loc[(fiscal_periods['fiscal_year'] == 2023), 'period_id']
accts = chart_of_accounts[chart_of_accounts['statement'] == 'income_statement'][['account_code', 'account_type', 'pl_line']]
h = journal_headers[(journal_headers['status'] == 'posted') & journal_headers['period_id'].isin(pids)]
l = journal_lines.merge(h[['journal_id']], on='journal_id').merge(accts, on='account_code')
l = l[l['account_type'] == 'income_statement']
l['amount'] = l['debit_amount'] - l['credit_amount']
l['amount'] = np.where(l['account_type'].isin(['asset', 'expense']), 1, -1) * (l['amount'] - l['credit_amount'])
result = l.groupby('pl_line', as_index=False)['amount'].sum()

```

* fixture `gl_accounting__clean_a` → `mismatch:row_count` 0 rows predicted, 4 expected
  * expected: `{"columns": ["pl_line", "amount"], "rows": [["cost_of_sales", 1897873.3699999999], ["finance_cost", 15325.949999999999], ["operating_expense", 1106500.0799999991]], "total_rows": 4}`
  * actual: `{"columns": ["pl_line", "amount"], "rows": [], "total_rows": 0}`
* fixture `gl_accounting__clean_b` → `mismatch:row_count` 0 rows predicted, 4 expected
  * expected: `{"columns": ["pl_line", "amount"], "rows": [["cost_of_sales", 854211.7199999999], ["finance_cost", 10164.21], ["operating_expense", 469892.84000000014]], "total_rows": 4}`
  * actual: `{"columns": ["pl_line", "amount"], "rows": [], "total_rows": 0}`
* fixture `gl_accounting__edge` → `mismatch:row_count` 0 rows predicted, 4 expected
  * expected: `{"columns": ["pl_line", "amount"], "rows": [["cost_of_sales", 212580.84000000003], ["finance_cost", 6310.090000000001], ["operating_expense", 213997.27000000002]], "total_rows": 4}`
  * actual: `{"columns": ["pl_line", "amount"], "rows": [], "total_rows": 0}`

## 8. FCS2-SYN-ACCOUNTING-GLAC0046-01-PY (python, F-basic) – grouping_or_grain

* failure category: `mismatch:column_count`; likely cause: output grain or grouping differs from the request; slices: financial_edge_case;in_distribution
* schema tables: journal_headers, fiscal_periods

Prompt (model input):

```text
python: Count posted journals entered after their (closed) period's closed_on date, by fiscal year, with the maximum days late (entry_date - closed_on). Return fiscal_year, late_journals, max_days_late. || tables: journal_headers(journal_id, period_id, posting_date, entry_date, source, category, status, reference, description, reversal_of) | fiscal_periods(period_id, fiscal_year, period_number, start_date, end_date, status, closed_on)
```

Generated code:

```python
m = journal_headers[journal_headers['status'] == 'posted'].merge(fiscal_periods, on='period_id', suffixes=('', '_p'))
m = m[(m['status_p'] == 'closed') & (m['period_id'] == 'closed')]
m = m[m['fiscal_year'] == 2023]
m['late_journals'] = (m['entry_date'] - m['closed_on']).dt.days
result = m[['journal_id', 'period_id', 'fiscal_year', 'late_journals']]

```

* fixture `gl_accounting__clean_a` → `mismatch:column_count` 4 columns predicted, 3 expected
  * expected: `{"columns": ["fiscal_year", "late_journals", "max_days_late"], "rows": [[2023, 1, 2], [2024, 4, 17]], "total_rows": 2}`
  * actual: `{"columns": ["journal_id", "period_id", "fiscal_year", "late_journals"], "rows": [], "total_rows": 0}`
* fixture `gl_accounting__clean_b` → `mismatch:column_count` 4 columns predicted, 3 expected
  * expected: `{"columns": ["fiscal_year", "late_journals", "max_days_late"], "rows": [[2023, 1, 5], [2024, 1, 10], [2025, 2, 20]], "total_rows": 3}`
  * actual: `{"columns": ["journal_id", "period_id", "fiscal_year", "late_journals"], "rows": [], "total_rows": 0}`
* fixture `gl_accounting__edge` → `mismatch:column_count` 4 columns predicted, 3 expected
  * expected: `{"columns": ["fiscal_year", "late_journals", "max_days_late"], "rows": [[2023, 2, 16], [2024, 1, 30]], "total_rows": 2}`
  * actual: `{"columns": ["journal_id", "period_id", "fiscal_year", "late_journals"], "rows": [], "total_rows": 0}`

## 9. FCS2-SEC-CORPORATE_REPORTING-FSDS0002-02-PY (python, F-basic) – execution_failure

* failure category: `runtime_error`; likely cause: generated code fails at execution (runtime_error); slices: financial_edge_case;paired_real_world
* schema tables: facts, submissions, companies

Prompt (model input):

```text
python: FY2024 net_income by company (NetIncomeLoss); 10-K/10-K/A fp=FY, consolidated (no coreg/segments), USD, ddate=period, latest filed wins, conflicting dups dropped. Cols: ticker, net_income. || tables: facts(fact_id, adsh, tag, ddate, qtrs, uom, coreg, segments, value) | submissions(adsh, cik, form, fp, fy, period, fye, filed, is_amendment) | companies(cik, ticker, name, sector, fye)
```

Generated code:

```python
import numpy as np
f = submissions[submissions['fye'] == 'amendment']
f = pd.Timestamp('2024-12-01')
f = companies[companies['fye'] == 'netincome'][['cik', 'ticker']]
f = f.merge(fact[['fact_id', 'adsh', 'fye']], on='fact_id')
f = f.groupby(['cik', 'ticker'], as_index=False).agg(net_income=('f', 'sum'))
f = f.groupby('cik', as_index=False).agg(net_income=('netincome', 'sum'))
result = f.groupby('ticker', as_index=False).agg(net_income=('netincome', 'sum'))
```

* fixture `sec_fsds__real_all` → `runtime_error` NameError: name 'fact' is not defined
  * expected: `{"columns": ["ticker", "net_income"], "rows": [["JPM", 58471000000.0], ["KO", 10631000000.0], ["XOM", 33680000000.0]], "total_rows": 25}`
  * actual: `null`
* fixture `sec_fsds__real_subset` → `runtime_error` NameError: name 'fact' is not defined
  * expected: `{"columns": ["ticker", "net_income"], "rows": [["KO", 10631000000.0], ["INTC", -18756000000.0], ["BAC", 27132000000.0]], "total_rows": 11}`
  * actual: `null`
* fixture `sec_fsds__edge` → `runtime_error` NameError: name 'fact' is not defined
  * expected: `{"columns": ["ticker", "net_income"], "rows": [["ALDR", 120000000.0], ["BRCH", 400000000.0], ["CEDR", 120000000.0]], "total_rows": 6}`
  * actual: `null`

## 10. FCS2-SEC-CORPORATE_REPORTING-FSDS0003-01-PY (python, F-basic) – execution_failure

* failure category: `runtime_error`; likely cause: generated code fails at execution (runtime_error); slices: financial_edge_case;paired_real_world
* schema tables: facts, submissions, companies

Prompt (model input):

```text
python: For fiscal year FY2022, report each company's operating income (tag OperatingIncomeLoss). Use annual filings only (form 10-K or 10-K/A with fp 'FY') and consolidated USD facts (coreg and segments empty, uom 'USD') for the current period (ddate equal to the filing period; qtrs 4 for flows, 0 for balances); identical duplicate facts count once, conflicting duplicates are ignored, and when a fiscal year has several filings each tag is taken from the latest-filed one (ties: highest adsh). Return ticker, operating_income, only for companies with a value. || tables: facts(fact_id, adsh, tag, ddate, qtrs, uom, coreg, segments, value) | submissions(adsh, cik, form, fp, fy, period, fye, filed, is_amendment) | companies(cik, ticker, name, sector, fye)
```

Generated code:

```python
import numpy as np
f = numpy.coconcept(pd.Timestamp('2022-01-01'), pd.Timestamp('2022-12-31'))
f = companies[cik][['cik', 'fye']]
f = f.merge(fact[['fact_id', 'fy']], on='fact_id')
f = f.groupby(['cik', 'ticker'], as_index=False).agg(operincome=('f', 'sum'))
b = b.groupby('cik', as_index=False).agg(operating_income=('operatingincome', 'sum'))
result = b.groupby('tier', as_index=False).agg(operating_income=('operatingincome', 'sum'))
```

* fixture `sec_fsds__real_all` → `runtime_error` NameError: name 'numpy' is not defined
  * expected: `{"columns": ["ticker", "operating_income"], "rows": [["CAT", 7904000000.0], ["KO", 10909000000.0], ["INTC", 2334000000.0]], "total_rows": 19}`
  * actual: `null`
* fixture `sec_fsds__real_subset` → `runtime_error` NameError: name 'numpy' is not defined
  * expected: `{"columns": ["ticker", "operating_income"], "rows": [["CAT", 7904000000.0], ["KO", 10909000000.0], ["INTC", 2334000000.0]], "total_rows": 9}`
  * actual: `null`
* fixture `sec_fsds__edge` → `runtime_error` NameError: name 'numpy' is not defined
  * expected: `{"columns": ["ticker", "operating_income"], "rows": [["ALDR", 160000000.0], ["BRCH", 500000000.0], ["DGWD", -97000000.0]], "total_rows": 5}`
  * actual: `null`

## 11. FCS2-SEC-CORPORATE_REPORTING-FSDS0003-02-PY (python, F-basic) – execution_failure

* failure category: `runtime_error`; likely cause: generated code fails at execution (runtime_error); slices: financial_edge_case;paired_real_world
* schema tables: facts, submissions, companies

Prompt (model input):

```text
python: What was operating income for each company in FY2022? Please only use the annual 10-K/10-K/A numbers for the consolidated company in USD, let a later amendment override the original filing, and skip facts reported twice with different values. Give me ticker, operating_income. || tables: facts(fact_id, adsh, tag, ddate, qtrs, uom, coreg, segments, value) | submissions(adsh, cik, form, fp, fy, period, fye, filed, is_amendment) | companies(cik, ticker, name, sector, fye)
```

Generated code:

```python
import numpy as np
f = submissions[submissions['fye'] == 2022]
f = companies[cik['ticker'] == 'amendment']
f = f.groupby('cik', as_index=False).agg(operincome=('amend', 'sum'))
f = f.groupby('cik').agg(operincome=('amend', 'sum'))
f = f.groupby('tik').agg(operincome=('oper', 'sum'))
result = f.groupby('tik').agg(operincome=('oper', 'sum'))
```

* fixture `sec_fsds__real_all` → `runtime_error` NameError: name 'cik' is not defined
  * expected: `{"columns": ["ticker", "operating_income"], "rows": [["CAT", 7904000000.0], ["KO", 10909000000.0], ["INTC", 2334000000.0]], "total_rows": 19}`
  * actual: `null`
* fixture `sec_fsds__real_subset` → `runtime_error` NameError: name 'cik' is not defined
  * expected: `{"columns": ["ticker", "operating_income"], "rows": [["CAT", 7904000000.0], ["KO", 10909000000.0], ["INTC", 2334000000.0]], "total_rows": 9}`
  * actual: `null`
* fixture `sec_fsds__edge` → `runtime_error` NameError: name 'cik' is not defined
  * expected: `{"columns": ["ticker", "operating_income"], "rows": [["ALDR", 160000000.0], ["BRCH", 500000000.0], ["DGWD", -97000000.0]], "total_rows": 5}`
  * actual: `null`

## 12. FCS2-SEC-CORPORATE_REPORTING-FSDS0001-01-PY (python, F-basic) – invalid_code

* failure category: `syntax_error`; likely cause: generated code does not parse; slices: financial_edge_case;paired_real_world
* schema tables: facts, submissions, companies

Prompt (model input):

```text
python: For fiscal year FY2023, report each company's revenue (first available of Revenues, RevenueFromContractWithCustomerExcludingAssessedTax, RevenueFromContractWithCustomerIncludingAssessedTax, SalesRevenueNet). Use annual filings only (form 10-K or 10-K/A with fp 'FY') and consolidated USD facts (coreg and segments empty, uom 'USD') for the current period (ddate equal to the filing period; qtrs 4 for flows, 0 for balances); identical duplicate facts count once, conflicting duplicates are ignored, and when a fiscal year has several filings each tag is taken from the latest-filed one (ties: highest adsh). Return ticker, revenue_tag, revenue (revenue_tag = the tag that supplied the value), only for companies with a value. || tables: facts(fact_id, adsh, tag, ddate, qtrs, uom, coreg, segments, value) | submissions(adsh, cik, form, fp, fy, period, fye, filed, is_amendment) | companies(cik, ticker, name, sector, fye)
```

Generated code:

```python
import numpy as np
f = numpy.coconcept(pd.Timestamp('2023-01-01'), pd.Timestamp('2023-12-31'))
fees = facts[(facts['fiscal'] == 2023) & (facts['fiscal'] == 2023)]
f = f.merge(fact[['fact_id', 'adsh']], on='fact_id')
f = f.groupby(['fact_id', 'fye', 'period'], as_index=False).agg(revenue_tag=('revenue_tag', 'sum'), pd.Timestamp('2023-12-31'))
result = f.groupby('revenue_tag', as_index=False).agg(revenue_tag=('revenue_tag', 'sum'))

```

* fixture `sec_fsds__real_all` → `syntax_error` SyntaxError: positional argument follows keyword argument (line 5)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["CAT", "Revenues", 67060000000.0], ["KO", "Revenues", 45754000000.0], ["XOM", "Revenues", 344582000000.0]], "total_rows": 27}`
  * actual: `null`
* fixture `sec_fsds__real_subset` → `syntax_error` SyntaxError: positional argument follows keyword argument (line 5)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["CAT", "Revenues", 67060000000.0], ["KO", "Revenues", 45754000000.0], ["INTC", "RevenueFromContractWithCustomerExcludingAssessedTax", 54228000000.0]], "total_rows": 14}`
  * actual: `null`
* fixture `sec_fsds__edge` → `syntax_error` SyntaxError: positional argument follows keyword argument (line 5)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["ALDR", "Revenues", 1250000000.0], ["BRCH", "RevenueFromContractWithCustomerExcludingAssessedTax", 6100000000.0], ["CEDR", "Revenues", 500000000.0]], "total_rows": 6}`
  * actual: `null`

## 13. FCS2-SEC-CORPORATE_REPORTING-FSDS0001-02-PY (python, F-basic) – invalid_code

* failure category: `syntax_error`; likely cause: generated code does not parse; slices: financial_edge_case;paired_real_world
* schema tables: facts, submissions, companies

Prompt (model input):

```text
python: FY2023 revenue by company (Revenues > RevenueFromContractWithCustomerExcludingAssessedTax > RevenueFromContractWithCustomerIncludingAssessedTax > SalesRevenueNet); 10-K/10-K/A fp=FY, consolidated (no coreg/segments), USD, ddate=period, latest filed wins, conflicting dups dropped. Cols: ticker, revenue_tag, revenue. || tables: facts(fact_id, adsh, tag, ddate, qtrs, uom, coreg, segments, value) | submissions(adsh, cik, form, fp, fy, period, fye, filed, is_amendment) | companies(cik, ticker, name, sector, fye)
```

Generated code:

```python
import numpy as np
f = submissions[submissions['fye'] == 2023][['cik', 'fye']]
f = f.merge(fact[['fact_id', 'adsh', 'fye']], on='fact_id').merge(companies[['cik', 'ticker']], on='cik')
f = f.groupby(['cik', 'ticker'], as_index=False)[['period', 'fye', 'period']].rename(columns={'tier': 'revenue_tag'})
revenue = revenue.merge(f, on='cik')
revenue = revenue[revenue['revenue'] >= f.date]
revenue = revenue.merge(f, on='revenue_tag')
revenue = revenue.merge(revenue, on='revenue_tag')
revenue = revenue.merge(revenue, on='revenue_tag')
revenue = revenue.merge(revenue_tag.rename(columns={'revenue_tag': 'revenue_tag'})
result = revenue_tag
```

* fixture `sec_fsds__real_all` → `syntax_error` SyntaxError: '(' was never closed (line 10)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["CAT", "Revenues", 67060000000.0], ["KO", "Revenues", 45754000000.0], ["XOM", "Revenues", 344582000000.0]], "total_rows": 27}`
  * actual: `null`
* fixture `sec_fsds__real_subset` → `syntax_error` SyntaxError: '(' was never closed (line 10)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["CAT", "Revenues", 67060000000.0], ["KO", "Revenues", 45754000000.0], ["INTC", "RevenueFromContractWithCustomerExcludingAssessedTax", 54228000000.0]], "total_rows": 14}`
  * actual: `null`
* fixture `sec_fsds__edge` → `syntax_error` SyntaxError: '(' was never closed (line 10)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["ALDR", "Revenues", 1250000000.0], ["BRCH", "RevenueFromContractWithCustomerExcludingAssessedTax", 6100000000.0], ["CEDR", "Revenues", 500000000.0]], "total_rows": 6}`
  * actual: `null`

## 14. FCS2-SEC-CORPORATE_REPORTING-FSDS0001-03-PY (python, F-basic) – invalid_code

* failure category: `syntax_error`; likely cause: generated code does not parse; slices: financial_edge_case;paired_real_world
* schema tables: facts, submissions, companies

Prompt (model input):

```text
python: Show each company's revenue for the fiscal year under review: ticker, revenue_tag, revenue. || tables: facts(fact_id, adsh, tag, ddate, qtrs, uom, coreg, segments, value) | submissions(adsh, cik, form, fp, fy, period, fye, filed, is_amendment) | companies(cik, ticker, name, sector, fye)
```

Generated code:

```python
import numpy as np
t = facts[facts['fiscal'] == pd.Timestamp('2024-12-31')]
t = t.merge(fact[['fact_id', 'adsh', 'fiscal']], on='fact_id')
t = t[t['fiscal'] == pd.Timestamp('2024-12-31'])]
t = t.merge(companies[['cik', 'ticker']], on='cik')
t = t[t['tier'].isin(['cik', 'tier']], on='cik')
t['revenue'] = t['revenue_tag'] + pd.offsets.MonthEnd(0)
result = t.groupby('revenue_tag', as_index=False).agg(revenue_tag=('revenue_tag', 'sum'),
                                                      formats=['format', 'min'], ascending=[False, True]).head(1)
```

* fixture `sec_fsds__real_all` → `syntax_error` SyntaxError: closing parenthesis ']' does not match opening parenthesis '(' (line 4)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["CAT", "Revenues", 67060000000.0], ["KO", "Revenues", 45754000000.0], ["XOM", "Revenues", 344582000000.0]], "total_rows": 27}`
  * actual: `null`
* fixture `sec_fsds__real_subset` → `syntax_error` SyntaxError: closing parenthesis ']' does not match opening parenthesis '(' (line 4)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["CAT", "Revenues", 67060000000.0], ["KO", "Revenues", 45754000000.0], ["INTC", "RevenueFromContractWithCustomerExcludingAssessedTax", 54228000000.0]], "total_rows": 14}`
  * actual: `null`
* fixture `sec_fsds__edge` → `syntax_error` SyntaxError: closing parenthesis ']' does not match opening parenthesis '(' (line 4)
  * expected: `{"columns": ["ticker", "revenue_tag", "revenue"], "rows": [["ALDR", "Revenues", 1250000000.0], ["BRCH", "RevenueFromContractWithCustomerExcludingAssessedTax", 6100000000.0], ["CEDR", "Revenues", 500000000.0]], "total_rows": 6}`
  * actual: `null`

