# Phase 1D – SEC Financial Statement Data Sets paired benchmark

Module `src/fincode_synth/paired/sources/sec_financials.py`, with the oracle and shared resolution code in `_sec_common.py`. Tests are in `tests/test_phase1_paired_sec.py`.

```
PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.paired.generate --only sec_financials --out data/interim/paired_sec
```

The trial run keeps all 82 families and rejects none: 656 records (328 SQL, 328 Pandas) from 37 templates in about 8 s. Repeat runs are byte-identical.

## Source and provenance

The data comes from the 1B extract `data/interim/sec_fsds`, built by `fincode_synth.ingest.sec_fsds`. It covers:
- 28 large US filers
- 10-K filings for FY2021–FY2024
- 29 curated us-gaap tags
- USD consolidated facts, both current and prior-year comparative

Every spec carries a `source` block. It records `data_origin: derived`, the public-domain SEC licence, the DERA URL, and a `source_version`. The `source_version` names the quarters (2021q1..2025q1, 13 zips) plus a 16-hex digest of the per-zip sha256 values in `data/manifests/sec_fsds.json`.

All records are tagged `paired_real_world`. The 76 families that also run on the edge fixture carry `financial_edge_case` as well. The records are for evaluation only.

## Schema and fixtures

| table | rows (all / subset / edge) | columns |
|---|---|---|
| `companies` | 28 / 14 / 6 | cik, ticker, name, sector, fye |
| `submissions` | 112 / 42 / 25 | adsh, cik, form, fp, fy, period, fye, filed, is_amendment |
| `facts` | 6,037 / 2,248 / 661 | fact_id (surrogate), adsh, tag, ddate, qtrs, uom, coreg, segments, value |
| `tags` | 29 / 29 / 30 | tag (latest version), version, tlabel, iord, crdr, datatype, statement |

**`real_all`** is the full extract, with facts copied unchanged. A test compares it against `facts.parquet`.

**`real_subset`** covers FY2022–2024 for 14 filers. They come from a seeded draw stratified by sector: one filer per sector, then random fill. The draw is repeated until the subset contains a January year end, a FY2022/23 restatement, a GrossProfit reporter and a filer with no NetIncomeLoss. With the default module seed (20264015) it holds AAPL, AMZN, BAC, BRK, CAT, CVX, DIS, INTC, JNJ, KO, MA, NVDA, PG and V. Dropping FY2021 and half the filers changes CAGR, coverage, sector totals and rankings.

**`edge`** is hand-crafted. It has six fictitious companies (CIKs 9900001–9900006), and none of its values come from real filers. It covers cases that never occur in the real window:

| company | edge cases |
|---|---|
| ALDR | A FY2023 10-K/A raises revenue from 1,210 to 1,250 and also amends gross profit and net income; operating income is not re-reported and keeps its original value. Also: an identical duplicate, a segment row, a co-registrant Assets row, a qtrs = 1 fact inside a 10-K, a mezzanine equity gap and NCI. |
| BRCH | January year end (`prior_year` convention); revenue reported only under RFCWC-Excl; conflicting FY2022 net income; a 10-Q that must be ignored. |
| CEDR | A bank, so no gross profit; a EUR revenue fact; a −2m restatement of liabilities and equity. |
| DGWD | Zero revenue; negative net income. |
| ELMW | September year end; SalesRevenueNet in FY2021 (a tags row is added for it); Revenues 800 and RFCWC 790 both reported in FY2024; FY2022 comparatives restated in the FY2023 10-K. |
| FIRS | First files in FY2022; ties with ALDR on FY2024 revenue and cash. |

## Business rules (20 ids)

| id | rule |
|---|---|
| SEC-ANN-01 | Use 10-K and 10-K/A filings only, with fp FY. A current value has ddate = period, with qtrs 4 for flows and 0 for balances. Comparatives never count as current values. |
| SEC-FY-01 | Use `fy` as declared. January year ends follow the `prior_year` convention. Fiscal years are not realigned. |
| SEC-AMD-01 | For each (tag, ddate), the latest-filed usable value wins; ties go to the highest adsh. A fact the amendment does not report keeps its original value. |
| SEC-CONS-01, SEC-USD-01 | Use only facts where coreg and segments are NULL and uom = USD. |
| SEC-DUP-01 | Identical duplicates collapse into one fact. A conflicting key is discarded. |
| SEC-REV-01 | Revenue tag precedence is Revenues > RFCWC-Excl > RFCWC-Incl > SalesRevenueNet, following ingest `METRIC_TAGS`. Tags are never summed. |
| SEC-MET-01 | Each metric comes from a single tag and is never derived from other tags. |
| SEC-NM/GM/OM-01 | Margins are NULL when revenue is missing or 0. Gross profit is the reported figure, or derived when not reported. |
| SEC-AVG-01, SEC-ROA-01 | The opening balance is the comparative in the same year's filing, so restatements flow through. ROA and ROE use the average balance. |
| SEC-FCF-01 | Free cash flow is CFO − capex, labelled as a proxy. |
| SEC-YOY-01, SEC-CAGR-01 | Growth uses each year's own resolved value. YoY divides by ABS(prior). CAGR requires both values to be > 0. |
| SEC-BSI-01 | The balance-sheet identity holds when Assets − LSE is within 0.5 USD. The equity gap is reported separately. |
| SEC-RST-01 | A value is restated when \|comparative(t+1) − original(t)\| > 0.5 USD, matching the 1B `restated` flag. |
| SEC-COV-01, SEC-RANK-01 | Coverage counts are over the core metrics. Rankings sort by value descending, then ticker ascending, and return exactly N rows. |

The SQL and Pandas references share one resolution chain: tag map → eligible facts → dedupe (`MIN = MAX`) → latest filed → precedence rank. The oracle, `FactBook`, is separate: pure Python over row dicts, and it never sees the references. A test confirms it matches the 1B `annual_metrics` table exactly on `real_all`, for both value and tag used, and for the next-year comparative.

## Templates and variants

The 37 templates span:
- metric lookups and sector totals
- net, gross and operating margins, and margin screens
- ROA and ROE
- the FCF proxy and FCF conversion
- YoY, growth series and CAGR
- restatement lists, summaries and comparative-vs-original checks
- the balance-sheet identity and equity gap
- missing core metrics, duplicate keys and conflicting facts
- coverage
- pivots and wide key-figure tables
- filing and fact joins
- fiscal-year and filing-lag metadata
- top-N and sector rankings (order significant)

Six families are real-only, because edge data would be meaningless there: filing_fact_listing (3, each for a named real filer), companies_by_sector, non_calendar_year_end and current_vs_comparative_counts.

Each family has four variants: a formal one plus three sampled from the conversational, abbreviated, business_terminology, ambiguous and compound styles. Ambiguous variants are `resolved_by_context`, with the definitions in `business_context.definitions`. Each variant is checked for its output columns and its literal tokens.

## Counts (records)

- **Category:** calculation 216, aggregation 96, filtering 72, validation 72, reconciliation 64, cleaning 56, joining 40, reshaping 40.
- **Difficulty:** intermediate 336, advanced 248, basic 72.
- **Style:** formal 164, conversational 110, compound 102, abbreviated 96, business_terminology 94, ambiguous 90.

## Test evidence

- **Hand-derived fixture.** A tiny fixture is built with no external data. The oracle, SQL and Pandas all reproduce hand-computed values for: amendments, identical and conflicting duplicates, exclusion of segment, coreg, EUR, qtrs = 1 and 10-Q facts, the revenue and cost-of-revenue fallbacks, comparatives and restatements.
- **Edge values.** Each edge value is checked by hand.
- **All families.** All 82 families pass `validate_family`, and the records pass `validate_record`.
- **Wrong references.** Five deliberately wrong references fail the correctness check:
  - ignoring the 10-K/A
  - summing balances across years
  - reading next-year comparatives as current (caught by PFE's FY2023 restatement)
  - taking the opening balance from the prior filing (caught by ELMW)
  - keeping conflicting duplicates

## Limitations

- **Narrow scope.** 28 filers and 29 tags; values are as filed.
- **Edge-only coverage of some rules.** The real window has no amendments, duplicates, non-USD, segment or coreg facts. Those rules are exercised by the edge fixture alone, so the edge fixture is attached to every family it applies to.
- **Sparse edge sectors.** The edge fixture spans five sectors and has no Energy company.
- **Proxies.** The FCF proxy and derived gross profit are FinCodeSynth definitions, not reported figures. Ratios compare fiscal years as labelled, even when year ends differ.
- **Degenerate checks.** duplicate_fact_keys and conflicting_annual_facts are empty on the real fixtures (`allow_degenerate`), so only the edge fixture tests them.
