"""Observable complexity of a benchmark task (Phase 1B protocol §2).

Complexity is assigned from features that can be read off the reference program and the record, never
from a generator's own difficulty label:

==========  =====================================================================================
feature     SQL (``eda.complexity`` sqlparse counts)          Pandas (``eda.complexity`` ast counts)
==========  =====================================================================================
joins       ``JOIN`` keywords                                  ``merge`` / ``merge_asof`` / ``join_asof``
                                                               calls and ``pd.merge`` / ``pd.concat``
grouping    ``GROUP BY`` clauses                               ``groupby`` / ``resample`` / ``pivot_table``
                                                               / ``pivot`` / ``crosstab`` calls
window      window functions (``OVER``)                        ``rolling``, ``expanding``, ``ewm``,
                                                               ``shift``, ``rank``, ``cum*``, ``diff``,
                                                               ``pct_change``, ``transform`` calls
nesting     CTE bodies + subqueries                            – (not observable in the same way: 0)
rules       number of business-rule ids the task cites (``schema.business_context.rule_ids``)
==========  =====================================================================================

Label (first matching rule):

* **complex** – ``joins ≥ 2`` or ``window ≥ 1`` or ``nesting ≥ 2`` or ``rules ≥ 4``;
* **simple** – ``joins = 0`` and ``grouping ≤ 1`` and ``window = 0`` and ``nesting = 0`` and ``rules ≤ 1``;
* **moderate** – everything else.

A business task (``task_family_id``) carries the highest label of its language implementations, so the
SQL and Pandas evaluation cases of one task are always counted at the same level.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from ..eda.complexity import operations

__all__ = ["LABELS", "features", "label", "record_features", "task_label"]

LABELS = ("simple", "moderate", "complex")
_PY_JOIN = {"method:merge", "method:merge_asof", "method:join_asof", "pd:merge", "pd:merge_asof", "pd:concat"}
_PY_GROUP = {"method:groupby", "method:resample", "method:pivot_table", "method:pivot", "method:crosstab",
             "pd:pivot_table", "pd:crosstab"}
_PY_WINDOW = {"method:rolling", "method:expanding", "method:ewm", "method:shift", "method:rank", "method:cumsum",
              "method:cumcount", "method:cummax", "method:cummin", "method:cumprod", "method:diff",
              "method:pct_change", "method:transform"}


def features(code: str, language: str, rule_ids: Iterable[str] = ()) -> dict[str, int]:
    """Observable complexity features of one reference program (see module docstring)."""
    ops = operations(code, language)
    if language == "sql":
        f = {"joins": ops.get("join", 0), "grouping": ops.get("group_by", 0), "window": ops.get("window", 0),
             "nesting": ops.get("cte", 0) + ops.get("subquery", 0)}
    else:
        f = {"joins": sum(ops.get(k, 0) for k in _PY_JOIN), "grouping": sum(ops.get(k, 0) for k in _PY_GROUP),
             "window": sum(ops.get(k, 0) for k in _PY_WINDOW), "nesting": 0}
    f["rules"] = len(set(rule_ids))
    f["operations"] = sum(ops.values())
    return f


def label(f: Mapping[str, int]) -> str:
    if f["joins"] >= 2 or f["window"] >= 1 or f["nesting"] >= 2 or f["rules"] >= 4:
        return "complex"
    if f["joins"] == 0 and f["grouping"] <= 1 and f["window"] == 0 and f["nesting"] == 0 and f["rules"] <= 1:
        return "simple"
    return "moderate"


def record_features(rec: Mapping[str, Any]) -> dict[str, int]:
    bc = (rec.get("schema") or {}).get("business_context") or {}
    return features(rec["reference"]["code"], rec["language"], bc.get("rule_ids") or [])


def task_label(labels: Iterable[str]) -> str:
    """Business-task label: the highest of its implementations' labels."""
    ls = list(labels)
    return max(ls, key=LABELS.index) if ls else "simple"
