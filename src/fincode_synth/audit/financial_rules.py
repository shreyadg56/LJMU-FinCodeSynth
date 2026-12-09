"""Financial-semantics rules used by the 1A audit (checklist item 10).

Every rule has an identifier (``FIN-xx``), a **level** and a definition that is stated in the
function docstring, repeated in :data:`RULES` and copied verbatim into the audit report, so the
thesis can cite one definition per finding.

* ``data`` rules are evaluated on the fixture tables (``data/raw/csv``) and count **rows**.
* ``record`` rules are evaluated on a reference (code + intent) through the static facts of
  :mod:`fincode_synth.audit.code_facts` and count **records**.
* ``exec`` rules need execution (differential or result inspection) and are evaluated by
  :mod:`fincode_synth.audit.dataset_audit`; their definitions live here.

Rules overlap by design (one record can violate several), so per-rule counts must never be
summed into a single "error rate".

Domain constants (which columns are monetary, which measures are non-additive, which regulatory
metrics are floors) are part of the rule definitions and are listed below.
"""
from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any, Callable, Mapping

import pandas as pd

from fincode_synth.common.normalize import intent_norm

from .code_facts import CodeFacts

__all__ = [
    "CURRENCY_TABLES",
    "FLOOR_METRICS",
    "MONEY_COLUMNS",
    "NON_ADDITIVE",
    "RULES",
    "DATA_RULES",
    "RECORD_RULES",
    "rule_by_id",
]

# ------------------------------------------------------------------------- domain constants
#: Monetary (currency-denominated, additive) columns per fixture table.
MONEY_COLUMNS: dict[str, tuple[str, ...]] = {
    "retail_transactions": ("gross_sales", "net_sales", "discount_amount", "cogs"),
    "ledger_entries": ("debit", "credit"),
    "account_transactions": ("amount", "fee"),
    "bank_accounts": ("balance",),
    "trades": ("notional", "pnl"),
    "exposures": ("ead", "rwa"),
    "loans": ("principal", "outstanding_balance"),
}
#: Tables whose rows carry their own ``currency`` column (3 currencies in the v1 fixture).
CURRENCY_TABLES = ("retail_transactions", "ledger_entries", "bank_accounts")
#: Non-additive measures: summing them across rows has no business meaning.
NON_ADDITIVE: dict[str, str] = {
    "metric_value": "regulatory ratio / percentage (regulatory_reports)",
    "threshold": "regulatory limit (regulatory_reports)",
    "pd": "probability of default (exposures)",
    "lgd": "loss-given-default rate (exposures)",
    "interest_rate": "annual interest rate (loans)",
    "delinquency_days": "days past due – a state, not a flow (loans)",
}
#: Regulatory metrics that are minimum requirements (breach when value < threshold).
FLOOR_METRICS = ("capital_ratio", "liquidity_coverage_ratio", "transaction_reporting_completeness")
#: Prudential *ratios* among the floor metrics (the earlier Phase-1A count used these two).
PRUDENTIAL_RATIOS = ("capital_ratio", "liquidity_coverage_ratio")
#: Regulatory metrics that are maximum limits (breach when value > threshold).
CEILING_METRICS = ("large_exposure_limit",)
#: Fact tables and their event-date column.
FACT_DATES = {
    "retail_transactions": "transaction_date", "account_transactions": "transaction_date",
    "trades": "trade_date", "ledger_entries": "entry_date", "exposures": "report_date",
    "regulatory_reports": "report_date", "market_prices": "price_date",
}
#: Dimension tables and their date columns.
DIMENSION_DATES = {
    "customers": ("signup_date",), "bank_accounts": ("open_date",),
    "loans": ("origination_date", "maturity_date"),
}

_ADDITIVE_FUNCS = {"SUM", "AVG", "sum", "mean"}
_SUM_FUNCS = {"SUM", "sum"}


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


# ===================================================================== data-level rules
def fin03_duplicate_txn_ids(t: Mapping[str, pd.DataFrame]) -> dict[str, Any]:
    """FIN-03 (data): ``account_transactions.txn_id`` is the natural primary key of a posted
    transaction; a row is a duplicate when its ``txn_id`` already occurred in an earlier row.
    Affected = rows beyond the first occurrence of each ``txn_id``; ``fully_identical`` counts
    those whose every column equals the first occurrence."""
    df = t["account_transactions"]
    dup = df["txn_id"].duplicated(keep="first")
    full = df.duplicated(keep="first")
    return {"affected": int(dup.sum()), "total": len(df),
            "detail": {"fully_identical_rows": int(full.sum()),
                       "distinct_txn_id": int(df["txn_id"].nunique()),
                       "duplicated_txn_ids": sorted(df.loc[dup, "txn_id"].tolist())}}


def _before(t: Mapping[str, pd.DataFrame], fact: str, fact_col: str, key: str, dim: str, dim_col: str) -> dict[str, Any]:
    left = t[fact]
    ref = t[dim].drop_duplicates(key).set_index(key)[dim_col]
    other = left[key].map(ref)
    bad = left[fact_col] < other  # ISO dates compare correctly as text
    return {"affected": int(bad.sum()), "total": len(left),
            "detail": {"rule": f"{fact}.{fact_col} < {dim}.{dim_col} (joined on {key})",
                       "orphans": int(other.isna().sum())}}


def fin06a_retail_before_signup(t):
    """FIN-06a (data): a retail transaction dated before its customer's ``signup_date``
    (``retail_transactions.transaction_date < customers.signup_date`` on ``customer_id``)."""
    return _before(t, "retail_transactions", "transaction_date", "customer_id", "customers", "signup_date")


def fin06b_txn_before_open(t):
    """FIN-06b (data): an account transaction dated before the account was opened
    (``account_transactions.transaction_date < bank_accounts.open_date`` on ``account_id``)."""
    return _before(t, "account_transactions", "transaction_date", "account_id", "bank_accounts", "open_date")


def fin06c_account_before_signup(t):
    """FIN-06c (data): an account opened before its owner became a customer
    (``bank_accounts.open_date < customers.signup_date`` on ``customer_id``)."""
    return _before(t, "bank_accounts", "open_date", "customer_id", "customers", "signup_date")


def fin06d_loan_before_signup(t):
    """FIN-06d (data): a loan originated before its borrower became a customer
    (``loans.origination_date < customers.signup_date`` on ``customer_id``)."""
    return _before(t, "loans", "origination_date", "customer_id", "customers", "signup_date")


def fin07a_closed_with_balance(t):
    """FIN-07a (data): a loan with ``status = 'closed'`` must have no outstanding balance;
    affected = closed loans with ``outstanding_balance > 0``."""
    df = t["loans"]
    closed = df["status"] == "closed"
    bad = closed & (_num(df["outstanding_balance"]) > 0)
    return {"affected": int(bad.sum()), "total": len(df), "detail": {"closed_loans": int(closed.sum())}}


def fin07b_current_but_delinquent(t):
    """FIN-07b (data): a loan with ``status = 'current'`` cannot be more than 30 days past due;
    affected = current loans with ``delinquency_days > 30``. (Also reported: ``past_due`` or
    ``default`` loans with 0 days past due, the mirror inconsistency.)"""
    df = t["loans"]
    dpd = _num(df["delinquency_days"])
    cur = df["status"] == "current"
    bad = cur & (dpd > 30)
    mirror = df["status"].isin(["past_due", "default"]) & (dpd == 0)
    return {"affected": int(bad.sum()), "total": len(df),
            "detail": {"current_loans": int(cur.sum()), "past_due_or_default_with_0_dpd": int(mirror.sum())}}


def fin08a_floor_ratio_mislabel(t):
    """FIN-08a (data): capital and liquidity-coverage ratios are **minimum** requirements, so a
    value below its threshold is a breach. Affected = rows of ``capital_ratio`` or
    ``liquidity_coverage_ratio`` with ``metric_value < threshold`` labelled ``within_limit``.
    The generator labels every metric ``breach`` iff ``metric_value > threshold``; the detail
    reports the same count for ``transaction_reporting_completeness`` (also a floor) and the
    floor-metric rows labelled ``breach`` although compliant."""
    df = t["regulatory_reports"]
    mv, th = _num(df["metric_value"]), _num(df["threshold"])
    below_within = (mv < th) & (df["status"] == "within_limit")
    above_breach = (mv > th) & (df["status"] == "breach")
    ratios = df["metric_name"].isin(PRUDENTIAL_RATIOS)
    floors = df["metric_name"].isin(FLOOR_METRICS)
    per_metric = {m: {"rows": int((df["metric_name"] == m).sum()),
                      "below_threshold_labelled_within_limit": int((below_within & (df["metric_name"] == m)).sum()),
                      "above_threshold_labelled_breach": int((above_breach & (df["metric_name"] == m)).sum())}
                  for m in sorted(df["metric_name"].unique())}
    label_rule_holds = bool(((mv > th) == (df["status"] == "breach")).all())
    return {"affected": int((below_within & ratios).sum()), "total": int(ratios.sum()),
            "detail": {"per_metric": per_metric,
                       "all_floor_metrics_hidden_breaches": int((below_within & floors).sum()),
                       "all_floor_metrics_false_breaches": int((above_breach & floors).sum()),
                       "generator_label_rule_breach_iff_value_gt_threshold": label_rule_holds,
                       "total_rows": len(df)}}


def fin09_ledger_debit_and_credit(t):
    """FIN-09 (data): a journal line posts either a debit or a credit; affected = ledger lines
    with both ``debit > 0`` and ``credit > 0``. The detail reports whether total debits equal
    total credits (a balanced ledger) per currency."""
    df = t["ledger_entries"]
    d, c = _num(df["debit"]), _num(df["credit"])
    both = (d > 0) & (c > 0)
    bal = {cur: round(float(d[df["currency"] == cur].sum() - c[df["currency"] == cur].sum()), 2)
           for cur in sorted(df["currency"].unique())}
    return {"affected": int(both.sum()), "total": len(df),
            "detail": {"debit_minus_credit_by_currency": bal,
                       "zero_debit_lines": int((d == 0).sum()), "zero_credit_lines": int((c == 0).sum())}}


def fin11c_date_ranges(t):
    """FIN-11c (data, informational): date coverage of fact vs dimension tables. Facts are all
    dated in 2024 while dimensions span earlier years; affected = fact rows outside 2024. The
    detail lists min/max per date column and the fact rows dated on day 29–31, which no
    v1 period filter can end on (``period()`` always ends on day 28)."""
    ranges: dict[str, Any] = {}
    outside, day29 = 0, 0
    total = 0
    for tab, col in sorted(FACT_DATES.items()):
        s = t[tab][col]
        ranges[f"{tab}.{col}"] = {"min": s.min(), "max": s.max(), "rows": len(s),
                                  "day_29_31_rows": int((s.str[8:10].astype(int) > 28).sum())}
        outside += int((~s.str.startswith("2024")).sum())
        day29 += ranges[f"{tab}.{col}"]["day_29_31_rows"]
        total += len(s)
    for tab, cols in sorted(DIMENSION_DATES.items()):
        for col in cols:
            s = t[tab][col]
            ranges[f"{tab}.{col}"] = {"min": s.min(), "max": s.max(), "rows": len(s)}
    return {"affected": outside, "total": total,
            "detail": {"ranges": ranges, "fact_rows_on_day_29_31": day29}}


def fin12_null_cells(t):
    """FIN-12 (data): count of NULL / blank cells in every fixture table. When it is 0, every
    missing-value check in the corpus has the constant answer 0 (see the record rule)."""
    per = {name: int((df.isna() | (df.astype(str).apply(lambda s: s.str.strip()) == "")).sum().sum())
           for name, df in sorted(t.items())}
    cells = sum(df.size for df in t.values())
    return {"affected": sum(per.values()), "total": cells, "detail": {"null_or_blank_by_table": per}}


def currency_mix(t: Mapping[str, pd.DataFrame]) -> dict[str, dict[str, int]]:
    """Rows per currency in each table that has a ``currency`` column (evidence for FIN-01)."""
    return {tab: {str(k): int(v) for k, v in t[tab]["currency"].value_counts().sort_index().items()}
            for tab in CURRENCY_TABLES}


# =================================================================== record-level rules
def _money_aggregated(f: CodeFacts, table: str, funcs=_ADDITIVE_FUNCS) -> list[str]:
    """Monetary columns of ``table`` that the reference aggregates with ``funcs``.

    For Python, a derived column is resolved to its source columns (``code_facts``)."""
    money = set(MONEY_COLUMNS.get(table, ()))
    hit: set[str] = set()
    for fn, col in f.aggregates:
        if fn not in funcs:
            continue
        if col in money:
            hit.add(col)
    if f.language == "python" and any(fn in funcs for fn, _ in f.aggregates):
        hit |= money & set(f.aggregated_sources)
    return sorted(hit)


def fin01a_mixed_ccy_retail(rec, f: CodeFacts):
    """FIN-01a (record): mixed-currency aggregation on ``retail_transactions``. The reference
    reads ``retail_transactions`` (rows in USD, GBP and EUR), applies SUM/AVG (Pandas
    ``sum``/``mean``, ``agg(...)``, ``pivot_table(aggfunc="sum")``) to a monetary column
    (gross_sales, net_sales, discount_amount, cogs, or a column derived from them) and the
    token ``currency`` does not occur in the code (no grouping, filtering or conversion by
    currency)."""
    if "retail_transactions" in f.tables and not f.mentions_currency:
        cols = _money_aggregated(f, "retail_transactions")
        return ",".join(cols) if cols else None
    return None


def fin01b_mixed_ccy_ledger(rec, f: CodeFacts):
    """FIN-01b (record): mixed-currency aggregation on ``ledger_entries`` – same definition as
    FIN-01a with monetary columns debit, credit (and columns derived from them, e.g.
    ``net_movement = debit - credit``)."""
    if "ledger_entries" in f.tables and not f.mentions_currency:
        cols = _money_aggregated(f, "ledger_entries")
        return ",".join(cols) if cols else None
    return None


def fin01c_mixed_ccy_banking_join(rec, f: CodeFacts):
    """FIN-01c (record): mixed-currency aggregation in the banking join. The reference joins
    ``account_transactions`` to ``bank_accounts`` (whose ``currency`` – USD/GBP/EUR – is the
    denomination of the transaction amount) and applies SUM/AVG to ``amount`` or ``fee``
    without using ``currency``."""
    if {"account_transactions", "bank_accounts"} <= set(f.tables) and not f.mentions_currency:
        cols = _money_aggregated(f, "account_transactions")
        return ",".join(cols) if cols else None
    return None


def fin01d_implicit_ccy_account_txn(rec, f: CodeFacts):
    """FIN-01d (record, extension): SUM/AVG of ``account_transactions.amount``/``fee`` **without**
    the join to ``bank_accounts``. The table has no currency column, so the reference adds
    amounts whose currency (that of the owning account, 3 currencies) is not even visible."""
    if "account_transactions" in f.tables and "bank_accounts" not in f.tables and not f.mentions_currency:
        cols = _money_aggregated(f, "account_transactions")
        return ",".join(cols) if cols else None
    return None


def fin02_gross_margin_basis(rec, f: CodeFacts):
    """FIN-02 (record): a margin ratio computed on the **gross** sales basis. The reference
    computes ``(Σ gross_sales − Σ cogs) / Σ gross_sales`` (it aggregates ``gross_sales`` and
    ``cogs``, divides, and names the result a margin) instead of the net-revenue basis
    ``(Σ net_sales − Σ cogs) / Σ net_sales``; ``gross_sales`` is the pre-discount amount, so
    the ratio overstates margin whenever discounts exist."""
    src = set(f.aggregated_sources)
    code = rec["code"]
    if {"gross_sales", "cogs"} <= src and "net_sales" not in src and "/" in code and "margin" in code:
        return "gross_sales basis"
    return None


_SYNONYMS = {"month": ("monthly", "month")}


def _stem(w: str) -> str:
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


def key_requested(key: str, intent: str) -> bool:
    """True when grouping key ``key`` is asked for by ``intent`` (see FIN-04)."""
    words = {_stem(w) for w in intent_norm(intent).split()}
    if key in _SYNONYMS and words & {_stem(s) for s in _SYNONYMS[key]}:
        return True
    toks = [tok for tok in key.lower().split("_") if tok and tok != "id"]
    return any(_stem(tok) in words for tok in toks)


def fin04_output_grain_mismatch(rec, f: CodeFacts):
    """FIN-04 (record): output-grain mismatch. The reference groups by a dimension that the
    request does not ask for, so the answer is at a finer grain than requested. A grouping key
    is *requested* when one of its name tokens (split on ``_``, ignoring ``id``), after plural
    stemming, occurs in the normalised intent, or when a documented synonym occurs
    (``month`` ↔ "monthly")."""
    extra = [k for k in f.group_keys if not key_requested(k, rec["intent"])]
    return ",".join(extra) if extra else None


def fin05_trivial_group_count(rec, f: CodeFacts):
    """FIN-05 (record): trivial group count. ``COUNT(DISTINCT c) … GROUP BY c`` – counting the
    distinct values of the grouping column itself – is 1 in every group by construction."""
    hits = sorted({c for fn, c in f.aggregates if fn in {"COUNT_DISTINCT", "nunique"} and c in f.group_keys})
    return ",".join(hits) if hits else None


def fin06b_exposed(rec, f: CodeFacts):
    """FIN-06b exposure (record): the reference joins account transactions to accounts and is
    therefore computed over the 136 transactions that pre-date their account's opening."""
    return "joins account_transactions to bank_accounts" if {"account_transactions", "bank_accounts"} <= set(f.tables) else None


def fin07a_exposed(rec, f: CodeFacts):
    """FIN-07a exposure (record): the reference aggregates ``loans.outstanding_balance`` without
    filtering on ``status``, so closed loans with a positive balance enter the total."""
    if "loans" in f.tables and "outstanding_balance" in f.aggregated_sources and "status" not in f.filter_columns:
        return "outstanding_balance aggregated without status filter"
    return None


def fin07b_exposed(rec, f: CodeFacts):
    """FIN-07b exposure (record): the reference selects loans by ``delinquency_days`` without
    reconciling ``status``, so 'current' loans more than 30 days past due are reported as
    delinquent."""
    if "loans" in f.tables and _DPD_FILTER.search(rec["code"]) and "status" not in f.filter_columns:
        return "delinquency filter without status"
    return None


# ``metric_value`` … ``>`` … ``threshold`` (through CAST(… AS REAL) or reports["…"] wrappers).
_GT_RULE = re.compile(r"metric_value[^<>=!;\n]{0,20}>(?!=)[^<>=!;\n]{0,30}?threshold")
# row-level predicate on days past due: CAST(delinquency_days AS REAL) > n  /  loans["delinquency_days"] > n
_DPD_FILTER = re.compile(r"delinquency_days(?:\s+AS\s+REAL\s*\)|\"\])?\s*>=?\s*\d+")


def fin08b_uniform_gt_rule(rec, f: CodeFacts):
    """FIN-08b (record): the reference flags a regulatory breach as ``metric_value > threshold``
    for **every** metric (no dependence on ``metric_name``), which is wrong for floor metrics
    (capital ratio, LCR, reporting completeness) where a breach is ``metric_value < threshold``."""
    code = rec["code"]
    if "regulatory_reports" in f.tables and _GT_RULE.search(code) and "metric_name" not in f.filter_columns \
            and "CASE" not in code.upper():
        return "metric_value > threshold for all metrics"
    return None


def fin09_exposed(rec, f: CodeFacts):
    """FIN-09 exposure (record): the reference aggregates ledger ``debit``/``credit`` (or a
    column derived from them) over lines that carry both a debit and a credit."""
    if "ledger_entries" in f.tables and {"debit", "credit"} & set(f.aggregated_sources):
        return ",".join(sorted({"debit", "credit"} & set(f.aggregated_sources)))
    return None


def fin10a_non_additive_sum(rec, f: CodeFacts):
    """FIN-10a (record): SUM of a non-additive measure – the reference applies SUM (Pandas
    ``sum``) to ``metric_value``, ``threshold``, ``pd``, ``lgd``, ``interest_rate`` or
    ``delinquency_days``. Ratios, probabilities, rates, limits and day counts must be averaged
    (weighted), counted or compared, never added across rows."""
    hits = sorted({c for fn, c in f.aggregates if fn in _SUM_FUNCS and c in NON_ADDITIVE})
    return ",".join(hits) if hits else None


def fin10b_rounded_pd_sum(rec, f: CodeFacts):
    """FIN-10b (record): ``ROUND(SUM(pd), 2)`` – PDs are 5-decimal probabilities; summing them is
    already meaningless (FIN-10a) and rounding the sum to 2 dp additionally destroys the
    information the measure carries."""
    hits = [c for fn, c, dp in f.rounded_aggregates if fn == "SUM" and c == "pd" and dp <= 2]
    return "ROUND(SUM(pd), 2)" if hits else None


def fin11a_dates_outside_2024(rec, f: CodeFacts):
    """FIN-11a (record): the reference contains a date literal outside calendar year 2024 (the
    only year covered by the fact tables). Expected to be 0 – the counterpart statistic, the
    share of date literals inside 2024, is reported as coverage evidence."""
    bad = sorted({d for d in f.date_literals if not d.startswith("2024-")})
    return ",".join(bad) if bad else None


def fin11b_period_ends_day28(rec, f: CodeFacts):
    """FIN-11b (record): the reporting period ends on day 28 of a month (``period()`` in the
    generator always uses day 28), so it is never a month-, quarter- or year-end and silently
    excludes the last 0–3 days of its final month."""
    ends = sorted({e for _, e in f.date_ranges if e[8:10] == "28"})
    return ",".join(ends) if ends else None


def fin12_null_check(rec, f: CodeFacts):
    """FIN-12 (record): the reference is a missing-value check (SQL ``IS NULL`` predicate or
    Pandas ``isna().sum()``). On the v1 fixture (0 NULL/blank cells) its answer is always zero,
    so the label carries no information; the execution audit confirms the all-zero results."""
    code = rec["code"]
    if re.search(r"\bIS\s+NULL\b", code, re.I) or ("null_count", "*") in f.aggregates:
        return "missing-value check"
    return None


def fin13_rewritten_intent_identical(rec, f: CodeFacts):
    """FIN-13 (record): ``rewritten_intent`` is byte-identical to ``intent``, so the field adds
    no paraphrase diversity although its name suggests a rewrite."""
    return "identical" if rec.get("rewritten_intent") == rec.get("intent") else None


def period_tail_rows(table_df: pd.DataFrame, date_col: str, end: str) -> int:
    """Rows dated after ``end`` but within the same calendar month (what a month-end period
    would include and a day-28 period excludes)."""
    y, m = int(end[:4]), int(end[5:7])
    last = date(y, m, calendar.monthrange(y, m)[1]).isoformat()
    s = table_df[date_col]
    return int(((s > end) & (s <= last)).sum())


# --------------------------------------------------------------------------- rule registry
def _doc(fn: Callable) -> str:
    return " ".join((fn.__doc__ or "").split())


DATA_RULES: list[tuple[str, str, Callable]] = [
    ("FIN-03", "Duplicated transaction IDs (account_transactions)", fin03_duplicate_txn_ids),
    ("FIN-06a", "Retail transaction before customer signup", fin06a_retail_before_signup),
    ("FIN-06b", "Account transaction before account opening", fin06b_txn_before_open),
    ("FIN-06c", "Account opened before customer signup", fin06c_account_before_signup),
    ("FIN-06d", "Loan originated before customer signup", fin06d_loan_before_signup),
    ("FIN-07a", "Closed loan with positive outstanding balance", fin07a_closed_with_balance),
    ("FIN-07b", "'current' loan more than 30 days past due", fin07b_current_but_delinquent),
    ("FIN-08a", "Capital/liquidity ratio below threshold labelled within_limit", fin08a_floor_ratio_mislabel),
    ("FIN-09", "Ledger line with both debit and credit > 0", fin09_ledger_debit_and_credit),
    ("FIN-11c", "Fact vs dimension date coverage (facts outside 2024)", fin11c_date_ranges),
    ("FIN-12", "NULL/blank cells in the fixture", fin12_null_cells),
]

RECORD_RULES: list[tuple[str, str, Callable]] = [
    ("FIN-01a", "Mixed-currency aggregation – retail_transactions", fin01a_mixed_ccy_retail),
    ("FIN-01b", "Mixed-currency aggregation – ledger_entries", fin01b_mixed_ccy_ledger),
    ("FIN-01c", "Mixed-currency aggregation – banking join", fin01c_mixed_ccy_banking_join),
    ("FIN-01d", "Implicit-currency aggregation – account_transactions without join", fin01d_implicit_ccy_account_txn),
    ("FIN-02", "Margin ratio on gross-sales basis", fin02_gross_margin_basis),
    ("FIN-04", "Output grain finer than requested", fin04_output_grain_mismatch),
    ("FIN-05", "Trivial group count COUNT(DISTINCT g) GROUP BY g", fin05_trivial_group_count),
    ("FIN-06b", "Exposed to transactions before account opening (join)", fin06b_exposed),
    ("FIN-07a", "Exposed to closed loans with balance (no status filter)", fin07a_exposed),
    ("FIN-07b", "Exposed to 'current' loans > 30 DPD (delinquency filter)", fin07b_exposed),
    ("FIN-08b", "Uniform 'metric_value > threshold' breach rule", fin08b_uniform_gt_rule),
    ("FIN-09", "Aggregates ledger debit/credit lines carrying both", fin09_exposed),
    ("FIN-10a", "SUM of a non-additive measure", fin10a_non_additive_sum),
    ("FIN-10b", "ROUND(SUM(pd), 2)", fin10b_rounded_pd_sum),
    ("FIN-11a", "Date literal outside 2024", fin11a_dates_outside_2024),
    ("FIN-11b", "Reporting period ends on day 28", fin11b_period_ends_day28),
    ("FIN-12", "Always-zero missing-value check", fin12_null_check),
    ("FIN-13", "rewritten_intent identical to intent", fin13_rewritten_intent_identical),
]

EXEC_RULE_DEFINITIONS = {
    "FIN-03": "FIN-03 (exec, differential): a reference is affected by duplicated transaction IDs when its "
              "result changes (DESIGN.md §5.4 comparison) after the rows whose txn_id already occurred are "
              "removed from account_transactions (CSV and SQLite copies of the fixture).",
}


#: One-line, citable form of every rule (the full definition is the function docstring).
SHORT_DEFINITIONS: dict[str, str] = {
    "FIN-01a:record": "SUM/AVG of a retail money column (USD/GBP/EUR rows) with no currency grouping, filter or conversion",
    "FIN-01b:record": "as FIN-01a for ledger debit/credit, including derived net movement",
    "FIN-01c:record": "SUM/AVG of amount/fee over the transaction–account join without currency",
    "FIN-01d:record": "SUM/AVG of account_transactions amount/fee without the join (currency not visible)",
    "FIN-02:record": "margin = (Σgross_sales − Σcogs)/Σgross_sales instead of the net-revenue basis",
    "FIN-03:data": "row whose txn_id already occurred in an earlier row",
    "FIN-03:exec": "result changes when the duplicate-txn_id rows are removed (differential execution)",
    "FIN-04:record": "groups by a dimension the intent does not request",
    "FIN-05:record": "COUNT(DISTINCT g) … GROUP BY g (always 1)",
    "FIN-06a:data": "retail transaction_date < customer signup_date",
    "FIN-06b:data": "transaction_date < account open_date",
    "FIN-06b:record": "reference joins transactions to accounts (uses FIN-06b rows)",
    "FIN-06c:data": "account open_date < customer signup_date",
    "FIN-06d:data": "loan origination_date < customer signup_date",
    "FIN-07a:data": "status = closed and outstanding_balance > 0",
    "FIN-07a:record": "aggregates outstanding_balance without a status filter",
    "FIN-07b:data": "status = current and delinquency_days > 30",
    "FIN-07b:record": "filters on delinquency_days without reconciling status",
    "FIN-08a:data": "capital ratio / LCR below threshold labelled within_limit (floor metrics)",
    "FIN-08b:record": "breach defined as metric_value > threshold for every metric",
    "FIN-09:data": "debit > 0 and credit > 0 on the same journal line",
    "FIN-09:record": "aggregates ledger debit/credit over such lines",
    "FIN-10a:record": "SUM of metric_value, threshold, pd, lgd, interest_rate or delinquency_days",
    "FIN-10b:record": "ROUND(SUM(pd), 2) on 5-decimal probabilities",
    "FIN-11a:record": "date literal outside 2024",
    "FIN-11b:record": "reporting period ends on day 28 (never a month end)",
    "FIN-11c:data": "fact row dated outside 2024",
    "FIN-12:data": "NULL or blank cell",
    "FIN-12:record": "missing-value check (always 0 on this fixture)",
    "FIN-13:record": "rewritten_intent identical to intent",
}


def rule_by_id() -> dict[str, dict[str, Any]]:
    """All rule definitions keyed by ``<id>:<level>`` (an id may have a data and a record part)."""
    out: dict[str, dict[str, Any]] = {}
    for rid, title, fn in DATA_RULES:
        out[f"{rid}:data"] = {"id": rid, "level": "data", "title": title, "definition": _doc(fn)}
    for rid, title, fn in RECORD_RULES:
        out[f"{rid}:record"] = {"id": rid, "level": "record", "title": title, "definition": _doc(fn)}
    for rid, text in EXEC_RULE_DEFINITIONS.items():
        out[f"{rid}:exec"] = {"id": rid, "level": "exec", "title": "Result changes when duplicate txn_id rows are removed",
                              "definition": text}
    for k, v in out.items():
        v["short"] = SHORT_DEFINITIONS[k]
    return dict(sorted(out.items()))


RULES = rule_by_id()
