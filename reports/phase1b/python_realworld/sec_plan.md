## SEC Financial Statement Data Sets - selection plan

Status: **ok**. Fiscal years 2021-2024, forms 10-K, 10-K/A; 28 filers across 10 sectors; quarterly zips needed: 2021q1, 2021q3, 2021q4, 2022q1, 2022q3, 2022q4, 2023q1, 2023q3, 2023q4, 2024q1, 2024q3, 2024q4, 2025q1 (13; 18 with a one-quarter amendment window).

| CIK | Ticker | Filer | Sector | FYE month | Calendar note |
|---:|---|---|---|---:|---|
| 320193 | AAPL | Apple Inc. | Information Technology | 09 | 52/53-week year ending last Saturday of September |
| 789019 | MSFT | Microsoft Corp | Information Technology | 06 | June 30 |
| 1045810 | NVDA | NVIDIA Corp | Information Technology | 01 | 52/53-week year ending last Sunday of January; fy = period year |
| 50863 | INTC | Intel Corp | Information Technology | 12 | 52/53-week year ending last Saturday of December |
| 51143 | IBM | International Business Machines Corp | Information Technology | 12 | December 31 |
| 858877 | CSCO | Cisco Systems, Inc. | Information Technology | 07 | 52/53-week year ending last Saturday of July |
| 1652044 | GOOGL | Alphabet Inc. | Communication Services | 12 | December 31 |
| 1326801 | META | Meta Platforms, Inc. | Communication Services | 12 | December 31 |
| 732712 | VZ | Verizon Communications Inc. | Communication Services | 12 | December 31 |
| 1744489 | DIS | The Walt Disney Company | Communication Services | 09 | 52/53-week year ending Saturday nearest September 30 |
| 1018724 | AMZN | Amazon.com, Inc. | Consumer Discretionary | 12 | December 31 |
| 1318605 | TSLA | Tesla, Inc. | Consumer Discretionary | 12 | December 31 |
| 354950 | HD | The Home Depot, Inc. | Consumer Discretionary | 01 | 52/53-week year ending Sunday nearest January 31; fy = period year - 1 |
| 104169 | WMT | Walmart Inc. | Consumer Staples | 01 | January 31; fy = period year |
| 80424 | PG | The Procter & Gamble Company | Consumer Staples | 06 | June 30 |
| 21344 | KO | The Coca-Cola Company | Consumer Staples | 12 | December 31 |
| 77476 | PEP | PepsiCo, Inc. | Consumer Staples | 12 | 52/53-week year ending last Saturday of December |
| 19617 | JPM | JPMorgan Chase & Co. | Financials (bank) | 12 | December 31; no CostOfRevenue/GrossProfit |
| 70858 | BAC | Bank of America Corp | Financials (bank) | 12 | December 31; no CostOfRevenue/GrossProfit |
| 1067983 | BRK | Berkshire Hathaway Inc. | Financials (insurance/conglomerate) | 12 | December 31 |
| 1403161 | V | Visa Inc. | Financials (payments) | 09 | September 30 |
| 1141391 | MA | Mastercard Inc | Financials (payments) | 12 | December 31 |
| 200406 | JNJ | Johnson & Johnson | Health Care | 12 | 52/53-week year ending Sunday nearest December 31 |
| 78003 | PFE | Pfizer Inc. | Health Care | 12 | December 31 |
| 731766 | UNH | UnitedHealth Group Inc | Health Care | 12 | December 31 |
| 34088 | XOM | Exxon Mobil Corp | Energy | 12 | December 31 |
| 93410 | CVX | Chevron Corp | Energy | 12 | December 31 |
| 18230 | CAT | Caterpillar Inc. | Industrials | 12 | December 31 |

Curated metrics (first available tag wins): `buybacks` = PaymentsForRepurchaseOfCommonStock; `capex` = PaymentsToAcquirePropertyPlantAndEquipment; `cash` = CashAndCashEquivalentsAtCarryingValue; `cff` = NetCashProvidedByUsedInFinancingActivities; `cfi` = NetCashProvidedByUsedInInvestingActivities; `cfo` = NetCashProvidedByUsedInOperatingActivities; `cost_of_revenue` = CostOfRevenue > CostOfGoodsAndServicesSold; `current_assets` = AssetsCurrent; `current_liabilities` = LiabilitiesCurrent; `dda` = DepreciationDepletionAndAmortization; `dividends_paid` = PaymentsOfDividends; `equity_incl_nci` = StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest; `gross_profit` = GrossProfit; `income_tax` = IncomeTaxExpenseBenefit; `liabilities_and_equity` = LiabilitiesAndStockholdersEquity; `long_term_debt_noncurrent` = LongTermDebtNoncurrent; `net_income` = NetIncomeLoss; `operating_income` = OperatingIncomeLoss; `profit_loss_incl_nci` = ProfitLoss; `retained_earnings` = RetainedEarningsAccumulatedDeficit; `revenue` = Revenues > RevenueFromContractWithCustomerExcludingAssessedTax > RevenueFromContractWithCustomerIncludingAssessedTax > SalesRevenueNet; `rnd_expense` = ResearchAndDevelopmentExpense; `sga_expense` = SellingGeneralAndAdministrativeExpense; `stockholders_equity` = StockholdersEquity; `total_assets` = Assets; `total_liabilities` = Liabilities.
