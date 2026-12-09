"""SQL and Pandas references for the pilot contracts and their single-defect negative controls.

Each workflow has one SQL template and one Pandas template whose keyword arguments default to the contract.
The **reference** is the template with its defaults; every **negative control** changes exactly one argument
(:data:`MUTATIONS`), so it differs from the reference by one deliberate defect and inherits every other rule.
The expected rejection reason of each control lives in the contract (:mod:`.contracts`), not here.

Conventions shared with the corpus: SQL is one read-only SQLite statement; Pandas code receives each table as
a DataFrame named after it (``pd``/``np`` pre-bound by the sandbox) and leaves its answer in ``result``.
The ``missing_values`` follow-up reuses the ``regional_margin`` references unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .contracts import CONTRACTS, FISCAL_PERIOD

__all__ = ["Implementation", "LANGUAGES", "MUTATIONS", "implementations", "posted_totals_pandas", "posted_totals_sql",
           "reference", "regional_margin_pandas", "regional_margin_sql"]

LANGUAGES = ("sql", "python")
_VERSION_COLS = ["txn_id", "account_id", "txn_date", "posting_date", "status", "currency", "amount"]
_FISCAL_Q1 = (FISCAL_PERIOD["period"]["start"], FISCAL_PERIOD["period"]["end"])


# ===================================================================== posted transaction totals
def posted_totals_sql(*, dedup: str = "resolve", currency_in_grain: bool = True, branch_region: bool = False,
                      posted_only: bool = True, period: tuple[str, str] | None = None,
                      date_column: str = "posting_date", end_inclusive: bool = True) -> str:
    """``dedup``: ``resolve`` (contract), ``distinct`` (exact duplicates only) or ``none``."""
    cols = ", ".join(_VERSION_COLS)
    if dedup == "resolve":
        head = (f"WITH versions AS (\n  SELECT DISTINCT {cols}\n  FROM transactions\n),\n"
                "txns AS (\n  SELECT *\n  FROM versions\n"
                "  WHERE txn_id IN (SELECT txn_id FROM versions GROUP BY txn_id HAVING COUNT(*) = 1)\n)\n")
        source = "txns"
    elif dedup == "distinct":
        head, source = f"WITH txns AS (\n  SELECT DISTINCT {cols}\n  FROM transactions\n)\n", "txns"
    elif dedup == "none":
        head, source = "", "transactions"
    else:
        raise ValueError(dedup)
    select = ["a.account_type", "t.currency" if currency_in_grain else "MAX(t.currency) AS currency"]
    group = ["a.account_type"] + (["t.currency"] if currency_in_grain else [])
    if branch_region:
        select.append("a.branch_region")
        group.append("a.branch_region")
    select += ["COUNT(*) AS posted_txn_count", "ROUND(SUM(t.amount), 2) AS total_amount"]
    where = (["t.status = 'posted'"] if posted_only else []) + ["t.currency IS NOT NULL", "t.amount IS NOT NULL"]
    if period is not None:
        col = f"t.{date_column}"
        where.append(f"{col} BETWEEN '{period[0]}' AND '{period[1]}'" if end_inclusive
                     else f"{col} >= '{period[0]}' AND {col} < '{period[1]}'")
    return (head + "SELECT " + ",\n       ".join(select) + f"\nFROM {source} t\n"
            "JOIN accounts a ON a.account_id = t.account_id\n"
            "WHERE " + "\n  AND ".join(where) + "\nGROUP BY " + ", ".join(group) + "\nORDER BY " + ", ".join(group))


def posted_totals_pandas(*, dedup: str = "resolve", currency_in_grain: bool = True, branch_region: bool = False,
                         posted_only: bool = True, period: tuple[str, str] | None = None,
                         date_column: str = "posting_date", end_inclusive: bool = True) -> str:
    lines = []
    if dedup in ("resolve", "distinct"):
        lines += [f"cols = {_VERSION_COLS!r}", "t = transactions[cols].drop_duplicates()"]
        if dedup == "resolve":
            lines.append("t = t[t.groupby('txn_id')['txn_id'].transform('size') == 1]")
    elif dedup == "none":
        lines.append("t = transactions")
    else:
        raise ValueError(dedup)
    conds = (["(t['status'] == 'posted')"] if posted_only else []) + ["t['currency'].notna()", "t['amount'].notna()"]
    if period is not None:
        col = f"t['{date_column}']"
        conds.append(f"{col}.between(pd.Timestamp('{period[0]}'), pd.Timestamp('{period[1]}'))" if end_inclusive
                     else f"({col} >= pd.Timestamp('{period[0]}')) & ({col} < pd.Timestamp('{period[1]}'))")
    lines.append("t = t[" + "\n      & ".join(conds) + "]")
    acct_cols = ["account_id", "account_type"] + (["branch_region"] if branch_region else [])
    lines.append(f"t = t.merge(accounts[{acct_cols!r}], on='account_id', how='inner')")
    keys = ["account_type"] + (["currency"] if currency_in_grain else []) + (["branch_region"] if branch_region else [])
    aggs = ([] if currency_in_grain else ["currency=('currency', 'max')"]) + [
        "posted_txn_count=('txn_id', 'size')", "total_amount=('amount', 'sum')"]
    lines.append(f"result = t.groupby({keys!r}, as_index=False).agg(\n    " + ",\n    ".join(aggs) + ")")
    lines.append("result['total_amount'] = result['total_amount'].round(2)")
    lines.append(f"result = result.sort_values({keys!r}).reset_index(drop=True)")
    return "\n".join(lines)


# ===================================================================== regional margin (net-sales basis)
_RATIO_SQL = {"net": "(total_net - total_cost) * 100.0 / total_net",
              "gross": "(total_net - total_cost) * 100.0 / total_gross"}


def regional_margin_sql(*, currency_in_grain: bool = True, branch_region: bool = False, denominator: str = "net",
                        method: str = "ratio_of_sums", zero_net_margin: str = "NULL", null_cost: str = "exclude",
                        null_adjustments: str = "zero") -> str:
    net = ("s.gross_sales - COALESCE(s.discount_amount, 0) - COALESCE(s.returns_amount, 0)"
           if null_adjustments == "zero" else "s.gross_sales - s.discount_amount - s.returns_amount")
    cost = "s.cost_of_sales" if null_cost == "exclude" else "COALESCE(s.cost_of_sales, 0)"
    line_cols = ["b.region", "s.currency"] + (["b.branch_region"] if branch_region else []) + [
        f"{net} AS net_sales", f"{cost} AS cost"] + (["s.gross_sales"] if denominator == "gross" else [])
    lines_cte = ("WITH lines AS (\n  SELECT " + ",\n         ".join(line_cols) + "\n  FROM sales_lines s\n"
                 "  JOIN branches b ON b.branch_id = s.branch_id"
                 + ("\n  WHERE s.cost_of_sales IS NOT NULL" if null_cost == "exclude" else "") + "\n),\n")
    keys = ["region"] + (["currency"] if currency_in_grain else []) + (["branch_region"] if branch_region else [])
    tot = ["region", "currency" if currency_in_grain else "MAX(currency) AS currency"] + (
        ["branch_region"] if branch_region else []) + ["SUM(net_sales) AS total_net", "SUM(cost) AS total_cost"]
    if denominator == "gross":
        tot.append("SUM(gross_sales) AS total_gross")
    if method == "average_of_lines":
        tot.append("AVG(CASE WHEN net_sales = 0 THEN NULL ELSE (net_sales - cost) * 100.0 / net_sales END) "
                   "AS avg_line_margin")
    totals_cte = ("totals AS (\n  SELECT " + ",\n         ".join(tot) + "\n  FROM lines\n  GROUP BY "
                  + ", ".join(keys) + "\n)\n")
    ratio = "avg_line_margin" if method == "average_of_lines" else _RATIO_SQL[denominator]
    out = ["region", "currency"] + (["branch_region"] if branch_region else []) + [
        "ROUND(total_net, 2) AS net_sales", "ROUND(total_cost, 2) AS cost",
        f"CASE WHEN ROUND(total_net, 2) = 0 THEN {zero_net_margin}\n            ELSE ROUND({ratio}, 2) END "
        "AS margin_pct"]
    order = ["region", "currency"] + (["branch_region"] if branch_region else [])
    return (lines_cte + totals_cte + "SELECT " + ",\n       ".join(out) + "\nFROM totals\nORDER BY "
            + ", ".join(order))


def regional_margin_pandas(*, currency_in_grain: bool = True, branch_region: bool = False, denominator: str = "net",
                           method: str = "ratio_of_sums", zero_net_margin: str = "NULL", null_cost: str = "exclude",
                           null_adjustments: str = "zero") -> str:
    lines = ["s = sales_lines.copy()"]
    if null_adjustments == "zero":
        lines.append("s['net_sales'] = (s['gross_sales'] - s['discount_amount'].fillna(0.0)\n"
                     "                - s['returns_amount'].fillna(0.0))")
    else:
        lines.append("s['net_sales'] = s['gross_sales'] - s['discount_amount'] - s['returns_amount']")
    if null_cost == "exclude":
        lines += ["s['cost'] = s['cost_of_sales']", "s = s[s['cost'].notna()]"]
    else:
        lines.append("s['cost'] = s['cost_of_sales'].fillna(0.0)")
    branch_cols = ["branch_id", "region"] + (["branch_region"] if branch_region else [])
    lines.append(f"s = s.merge(branches[{branch_cols!r}], on='branch_id', how='inner')")
    if method == "average_of_lines":
        lines.append("s['line_margin'] = ((s['net_sales'] - s['cost']) * 100.0\n"
                     "                   / s['net_sales'].where(s['net_sales'] != 0))")
    keys = ["region"] + (["currency"] if currency_in_grain else []) + (["branch_region"] if branch_region else [])
    aggs = ([] if currency_in_grain else ["currency=('currency', 'max')"]) + [
        "total_net=('net_sales', 'sum')", "total_cost=('cost', 'sum')"]
    if denominator == "gross":
        aggs.append("total_gross=('gross_sales', 'sum')")
    if method == "average_of_lines":
        aggs.append("avg_line_margin=('line_margin', 'mean')")
    lines.append(f"g = s.groupby({keys!r}, as_index=False).agg(\n    " + ",\n    ".join(aggs) + ")")
    lines.append("nonzero = g['total_net'].round(2) != 0")
    if method == "average_of_lines":
        lines.append("margin = g['avg_line_margin'].where(nonzero)")
    else:
        den = "total_net" if denominator == "net" else "total_gross"
        lines.append(f"margin = (g['total_net'] - g['total_cost']) * 100.0 / g['{den}'].where(nonzero)")
    if zero_net_margin != "NULL":
        lines.append(f"margin = margin.where(nonzero, {float(zero_net_margin)!r})")
    out = ["region", "currency"] + (["branch_region"] if branch_region else [])
    cols = [f"'{c}': g['{c}']" for c in out] + ["'net_sales': g['total_net'].round(2)",
                                                  "'cost': g['total_cost'].round(2)", "'margin_pct': margin.round(2)"]
    lines.append("result = pd.DataFrame({" + ",\n                       ".join(cols) + "})")
    lines.append(f"result = result.sort_values({out!r}).reset_index(drop=True)")
    return "\n".join(lines)


# ===================================================================== registry
_TEMPLATES = {
    "posted_totals": (posted_totals_sql, posted_totals_pandas, {}),
    "fiscal_boundary": (posted_totals_sql, posted_totals_pandas, {"period": _FISCAL_Q1}),
    "regional_margin": (regional_margin_sql, regional_margin_pandas, {}),
    "missing_values": (regional_margin_sql, regional_margin_pandas, {}),
}

# control id -> the single template argument it changes (defects described in the contracts)
MUTATIONS: dict[str, dict[str, dict[str, Any]]] = {
    "posted_totals": {
        "cross_currency": {"currency_in_grain": False},
        "double_count": {"dedup": "none"},
        "conflicting_duplicates_kept": {"dedup": "distinct"},
        "branch_region_in_grain": {"branch_region": True},
        "non_posted_included": {"posted_only": False},
    },
    "regional_margin": {
        "cross_currency": {"currency_in_grain": False},
        "gross_sales_denominator": {"denominator": "gross"},
        "average_of_line_margins": {"method": "average_of_lines"},
        "branch_region_in_grain": {"branch_region": True},
        "zero_net_sales_as_zero": {"zero_net_margin": "0.0"},
    },
    "fiscal_boundary": {
        "transaction_date_basis": {"date_column": "txn_date"},
        "calendar_quarter": {"period": ("2025-01-01", "2025-03-31")},
        "end_date_exclusive": {"end_inclusive": False},
    },
    "missing_values": {
        "null_cost_as_zero": {"null_cost": "zero"},
        "null_adjustments_propagate": {"null_adjustments": "propagate"},
    },
}


@dataclass(frozen=True)
class Implementation:
    contract_id: str
    impl_id: str  # "reference" or a negative-control id
    language: str  # sql | python
    code: str
    mutation: tuple[tuple[str, Any], ...] = ()

    @property
    def role(self) -> str:
        return "reference" if self.impl_id == "reference" else "negative_control"


def _build(contract_id: str, language: str, overrides: dict[str, Any]) -> str:
    sql_t, pd_t, base = _TEMPLATES[contract_id]
    kwargs = {**base, **overrides}
    return (sql_t if language == "sql" else pd_t)(**kwargs).strip()


def reference(contract_id: str, language: str) -> Implementation:
    return Implementation(contract_id, "reference", language, _build(contract_id, language, {}))


def implementations(contract_id: str) -> list[Implementation]:
    """Reference first, then the contract's negative controls in declaration order, for both languages."""
    con = CONTRACTS[contract_id]
    declared = [nc.control_id for nc in con.negative_controls]
    if declared != list(MUTATIONS[contract_id]):
        raise ValueError(f"{contract_id}: controls {declared} do not match mutations {list(MUTATIONS[contract_id])}")
    out = []
    for lang in LANGUAGES:
        out.append(reference(contract_id, lang))
        for cid, change in MUTATIONS[contract_id].items():
            if len(change) != 1:
                raise ValueError(f"{contract_id}/{cid}: a negative control changes exactly one argument")
            code = _build(contract_id, lang, change)
            if code == reference(contract_id, lang).code:
                raise ValueError(f"{contract_id}/{cid}: mutation does not change the {lang} code")
            out.append(Implementation(contract_id, cid, lang, code, tuple(sorted(change.items()))))
    return out
