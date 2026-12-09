## UCI Online Retail II - data-quality profile

Rows: **1,067,371** (Year 2009-2010: 525,461, Year 2010-2011: 541,910). After removing the later sheet's copy of 2010-12-01-2010-12-09 (22,523 lines, 22,523 identical to the earlier sheet, 0 differing): **1,044,848** lines, 53,628 invoices, 5,942 customers, 43 countries, 5,278 product codes, 2009-12-01 to 2011-12-09.

| Anomaly | Count (lines unless stated) | Proposed treatment |
|---|---:|---|
| Sheet overlap (Dec 1-9 2010 in both sheets) | 22,523 | Drop the later sheet's copy (verified line-for-line identical) before any aggregate; keep `sheet` for lineage. |
| Cancellations (Invoice 'C...') | 19,165 | Returns/credit notes: include in net revenue (negative), exclude from gross sales and order counts; never match by invoice number (no reference). |
| Non-product codes (POST, DOT, C2, M, D, BANK CHARGES, AMAZONFEE, CRUK, ADJUST*, B, S, TEST*, PADS, gift_*) | 5,832 | Exclude from product revenue, product counts and basket metrics; report postage/fees separately; tasks must state the rule. |
| Bad-debt adjustments (Invoice 'A...', code B, negative price) | 6 | Accounting adjustments, not sales: exclude from revenue; only used in reconciliation tasks. |
| Negative quantity, not cancelled | 3,391 | Stock write-offs (damaged/lost/'check'), price 0, no customer: value 0; exclude from sales and unit counts. |
| Zero price on product lines | 2,581 | Keep as free/unpriced lines (value 0); exclude from average-price metrics; do not impute prices. |
| Missing Customer ID | 235,287 | Keep for revenue totals; exclude from customer-level metrics (RFM, retention, per-customer averages); never zero-fill or impute. |
| Missing Description | 4,275 | Keep (almost all are zero-price stock adjustments/unpriced lines); never fill silently; product naming uses the modal description per code. |
| Descriptions with leading/trailing blanks; one StockCode with a trailing blank | 208,682 | Keep raw values; string predicates in tasks use TRIM()/str.strip() explicitly; group products by stock_code, not description. |
| Exact duplicate lines | 11,812 | Flag, do not drop by default (no line id proves they are errors); dedup only in tasks whose contract says so (financial_edge_case slice). |
| Exactly offsetting sale/cancel pairs (pairs; e.g. 80,995 units) | 6,106 | Keep both lines so net revenue nets to zero; robust statistics (median, trimmed) for line-value distributions. |
| Prices with sub-penny precision (e.g. 0.001) | 18 | Store as REAL; compute line value = quantity*price and round only at reporting (2 dp, GBP); compare with tolerance. |
| Country names (EIRE, RSA, Unspecified, European Community, Channel Islands) | 20,376 | Keep source values; any normalisation (EIRE -> Ireland) is an explicit mapping table, 'Unspecified' stays unknown. |

Revenue (GBP, overlap removed): gross product sales 19,700,954.44; product returns -719,656.34; net product sales 18,981,298.10; non-product net 76,078.10; bad-debt adjustments -147,614.08.
Returns matching: of 17,641 product-return lines with a customer, 16,109 (91.3%) have an earlier sale of the same code to the same customer, 15,871 are fully covered by earlier quantity; 332 return lines have no customer.
Missing Customer ID: 235,287 lines (22.5%), GBP 2,566,093.08 of net line value.
