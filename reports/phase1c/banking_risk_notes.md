# Phase 1C – synthetic v2: banking, trading, credit-risk and regulatory databases

Code: `synthetic_v2/domains/{core_banking,treasury_trading,credit_risk,regulatory_reporting}.py` plus `_bank_risk_common.py` (calendars, rule functions, paraphrase-checking spec factory); tests in `tests/test_phase1_synth_bank_risk.py`. The four-module build runs in about 16 s: 280/280 families kept, 1,131 SQL + 1,131 Pandas records, 47 templates, 16 fixtures, byte-identical `tasks.jsonl` across runs.

## Schema decisions

Tables are typed with PK/FK/CHECK constraints; every column has a unit and an additivity label. Each database has `clean_a` and `clean_b` (different seeds and sizes), `edge` (hand-crafted scenarios on a small simulation) and `quality` (controlled defects, each with a negative control).

- **core_banking (2022–2025):** customers, currencies, accounts, transactions (self-FK `reversal_of`), month-end balance_snapshots, a UK-style business calendar, month-end FX rates, an effective-dated fee tariff, and an all-text statement feed.
- **treasury_trading (2023–2025):** exchange calendar, desks, counterparties, instruments (price multiplier, T+n lag, listing and maturity dates), versioned trades, prices on trading days only, and USD FX rates.
- **credit_risk (quarter-ends 2023–2025):** borrowers, rating scale, loans, repayment schedules, payments, loan snapshots, exposures (PD, LGD, EAD) and collateral.
- **regulatory_reporting (month-ends 2023–2025):** legal entities (one-level groups with reporting windows), a metric catalogue (unit, direction, frequency, ratio components), effective-dated limits, versioned observations, large exposures, return obligations and submissions.

Snapshots, dormancy, DPD/status, ratios and `LE_MAX_PCT` are derived from the underlying events, never generated independently.

## Conventions (46 rules: BNK-, TRD-, RSK-, REG-)

**Sign and ledger (BNK-TXN-01/02/03)**
- Amounts are unsigned; CR adds to the balance, DR subtracts.
- The ledger includes `posted` and `reversed` rows.
- Activity counts `posted` rows that are not reversals.
- posting_date is the next business day; period assignment uses posting_date.

**FX**
- Banking uses the month-end rate of the posting month. Same currency converts at 1.0.
- A missing rate is never treated as 0: the row is excluded and listed. A group with no convertible rows gives a NULL total.
- Trading uses the latest USD rate on or before the date.

**As-of rules**
- Prices and FX use the latest value on or before the date.
- Trades use the latest version, optionally "as known on" a date.
- Regulatory values use the latest version, with the limit in force at the reporting date.

**Non-additive measures are never summed.** Ratios are computed from summed numerators and denominators: NPL ratio, group capital ratios and coverage. PD and LGD are EAD-weighted, and VWAP is Σ(q·p)/Σq.

**Arithmetic.** Divisions use `*1.0` or `*100.0`. No reference uses ROUND.

**Credit**
- DPD is measured from the oldest uncovered installment, with payments applied in order and a 0.005 tolerance.
- Status: current at DPD 0, past_due at 1–90, default above 90, closed exactly when the balance is 0.
- The expected-loss figure is a synthetic EAD×PD×LGD proxy, not IFRS 9.

**Regulatory**
- Breaches depend on direction: a minimum metric breaches when value < limit, a maximum metric when value > limit. A value exactly at the limit is compliant.
- RAG: AMBER means compliant but beyond the warning threshold. A value exactly at the warning threshold is GREEN.
- Headroom is a percentage of the limit, with ties broken by metric_code.
- Timeliness is judged on the earliest submission; resubmissions never cure lateness.
- Limits are illustrative, for example CET1 7.0% tightening to 7.5% from 2025, leverage 3.25% tightening to 3.5%, LCR/NSFR 100%, and largest exposure 25% of Tier 1.
- **These are teaching values, not jurisdiction-specific requirements or advice.**

## Edge cases and expected treatment

**Banking**
- Same-month and cross-month reversals: the ledger keeps both legs; activity drops both.
- Pending holds are excluded. Weekend and Easter value dates roll forward.
- Exact duplicates and triplicates are flagged under the documented key; near-duplicates and pending copies are not.
- A missing CHF rate makes those rows unconvertible.
- Fee mis-charges are checked against the tariff in force on the fee date.
- Dormancy uses an end-of-month-clipped cutoff.
- Injected snapshot breaks.
- Feed lines with thousands separators, three decimals, dd/mm or impossible dates, and mixed-case directions.

**Trading**
- Amend and cancel chains, including bitemporal views.
- Good-Friday T+2 settlement and wrong settlement dates. In the quality fixture, a superseded wrong version is not flagged.
- Price and FX gaps; a bond that matures and an IPO inside the window.
- Zero and short positions; notional ties.

**Credit**
- DPD of exactly 0, 1, 30, 31, 60, 61, 90, 91 and 180.
- A split payment that covers an installment; a payment 0.01 short.
- A prepaid loan that is closed.
- LTV of exactly 0.5, 0.8 and 1.0; collateral valued after the reporting date is ignored.
- Equal-EAD ties; a loan rated A that later defaults (rating D).

**Regulatory**
- Values exactly at the minimum or maximum limit and at the warning threshold.
- The 2025 limit change turns 7.2 and 3.4 into breaches.
- A restatement cures one breach (TC 10.2→12.0) and creates another (NSFR 101→99.5).
- Equal zero headroom.
- Ratios inconsistent with their components, plus a 0.008 difference within tolerance.
- A large exposure of exactly 25%.
- Missing observations; entities that start or stop reporting.
- Submissions on the due date, one day late, or missing; a late resubmission after an on-time original.

**Quality fixtures**
- Real NULLs, orphans, invalid or lower-case codes.
- Statuses inconsistent with DPD; chronology violations.
- A version recorded before the period end, while one recorded on the period end is valid.
- Negative values, while 0 is valid.

## Templates (47)

- **core_banking (84 families):** balance_rollforward_breaks, reversal_pairing, effective_activity_by_dimension, reporting_currency_activity, unconvertible_transactions, dormant_accounts, customer_net_flows, duplicate_postings, non_business_day_postings, month_end_balance_position, statement_feed_loading, fee_tariff_check, data_quality_profile.
- **treasury_trading (65):** live_trade_state, notional_by_dimension_usd, vwap_by_instrument, position_mark_to_market, price_move_pnl, missing_price_detection, settlement_date_check, top_counterparties, amendment_history.
- **credit_risk (62):** loan_status_consistency, dpd_bucket_distribution, npl_ratio, ead_weighted_risk_parameters, ecl_proxy_by_dimension, rating_migration_matrix, ltv_band_distribution, dpd_from_schedule, loan_chronology_check, top_borrowers_by_ead.
- **regulatory_reporting (69):** limit_breach_detection, rag_status_by_metric, rag_summary_by_entity, worst_headroom_metric, submission_timeliness_detail, submission_timeliness_summary, metric_period_change, group_ratio_of_sums, ratio_component_reconciliation, large_exposure_check, missing_observations, restatement_audit, metric_pivot, breach_history, observation_quality_checks.

## Counts (records across both languages)

| Breakdown | Counts |
|---|---|
| Category | aggregation 728, validation 496, calculation 434, joining 158, reconciliation 144, cleaning 100, reshaping 88, filtering 60, loading 54 |
| Difficulty | intermediate 1,138, advanced 876, basic 248 |
| Style | formal 560, compound 398, conversational 388, abbreviated 362, business_terminology 346, ambiguous 208 |

## v1 defects fixed

| v1 defect | v2 fix |
|---|---|
| Few templates, duplicates | 47 templates, 280 distinct and non-degenerate families |
| All-TEXT columns, no keys | Typed PK/FK/CHECK schema with units and additivity |
| Single year | Multi-year data with holiday calendars |
| No paraphrases | 3–5 validated styles per family; ambiguous variants resolved by context |
| Inconsistent balances and loan statuses | Derived from events; invariant tests |
| Artificial RWA | Component-based ratios with a reconciliation template |
| Single upper-threshold breach rule | Directional limits, RAG, headroom, effective dates |
| Random prices | Random walk on trading days with explicit gaps |
| SUM over non-additive measures | Weighted or ratio-of-sums aggregation |
| Trivial null checks | Profiling on quality fixtures with real NULLs and controls |
| No expected outputs | Oracle-validated outputs per fixture in both languages; mutated references rejected in tests |
