"""Result comparison rules (DESIGN.md §5.4).

Defaults, overridable per task through ``rules``:

* column **names ignored**; column **order significant** unless ``allow_column_permutation``;
  the number of columns must match;
* row order ignored (multiset) unless ``order_matters``; duplicates are significant;
* numbers equal when ``|a-b| <= abs_tol + rel_tol*|b|`` (``abs_tol=1e-6``, ``rel_tol=1e-9``);
  ``round_dp`` rounds both sides first;
* ``None == None``; booleans equal SQLite 0/1; a scalar equals a 1×1 frame with the same value;
* an execution error, a timeout or a truncated result never matches.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import permutations
from typing import Any, Mapping, Sequence

__all__ = ["CompareRules", "compare_results", "values_equal"]


@dataclass(frozen=True)
class CompareRules:
    order_matters: bool = False
    allow_column_permutation: bool = False
    abs_tol: float = 1e-6
    rel_tol: float = 1e-9
    round_dp: int | None = None
    ignore_case_strings: bool = False

    @classmethod
    def from_mapping(cls, m: Mapping[str, Any] | None) -> "CompareRules":
        if not m:
            return cls()
        fields = {k: m[k] for k in cls.__dataclass_fields__ if k in m}
        return cls(**fields)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def values_equal(a: Any, b: Any, rules: CompareRules = CompareRules()) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        if isinstance(a, bool) and isinstance(b, bool):
            return a == b
        other = b if isinstance(a, bool) else a
        flag = a if isinstance(a, bool) else b
        return _is_num(other) and other in (0, 1) and bool(other) == flag
    if _is_num(a) and _is_num(b):
        x, y = float(a), float(b)
        if rules.round_dp is not None:
            x, y = round(x, rules.round_dp), round(y, rules.round_dp)
        if math.isinf(x) or math.isinf(y):
            return x == y
        return abs(x - y) <= rules.abs_tol + rules.rel_tol * abs(y)
    if isinstance(a, str) and isinstance(b, str):
        return a.casefold() == b.casefold() if rules.ignore_case_strings else a == b
    return a == b


def _sort_key(row: Sequence[Any], rules: CompareRules) -> tuple:
    key = []
    for v in row:
        if v is None:
            key.append((0, ""))
        elif isinstance(v, bool):
            key.append((1, float(v)))
        elif _is_num(v):
            f = float(v) if rules.round_dp is None else round(float(v), rules.round_dp)
            # 6 significant figures so tolerance-equal values sort together; boundary cases are
            # caught by the greedy fallback in _multiset_equal
            key.append((1, float(f"{f:.6g}")))
        else:
            key.append((2, str(v).casefold() if rules.ignore_case_strings else str(v)))
    return tuple(key)


def _rows_equal(r1: Sequence[Any], r2: Sequence[Any], rules: CompareRules) -> bool:
    return len(r1) == len(r2) and all(values_equal(x, y, rules) for x, y in zip(r1, r2))


def _multiset_equal(rows_a: list, rows_b: list, rules: CompareRules) -> bool:
    if len(rows_a) != len(rows_b):
        return False
    sa = sorted(rows_a, key=lambda r: _sort_key(r, rules))
    sb = sorted(rows_b, key=lambda r: _sort_key(r, rules))
    if all(_rows_equal(x, y, rules) for x, y in zip(sa, sb)):
        return True
    if len(rows_a) > 3000:  # greedy fallback is quadratic
        return False
    remaining = list(rows_b)
    for r in rows_a:
        for i, cand in enumerate(remaining):
            if _rows_equal(r, cand, rules):
                del remaining[i]
                break
        else:
            return False
    return True


def _as_frame(res: Mapping[str, Any]) -> tuple[list[str], list[list[Any]]]:
    return list(res.get("columns") or []), [list(r) for r in (res.get("rows") or [])]


def _project(rows: list[list[Any]], order: Sequence[int]) -> list[list[Any]]:
    return [[r[i] for i in order] for r in rows]


def compare_results(pred: Mapping[str, Any] | None, gold: Mapping[str, Any] | None,
                    rules: CompareRules | Mapping[str, Any] | None = None) -> tuple[bool, str]:
    """Return ``(match, reason)``. ``pred``/``gold`` are canonical results (or ``None`` on error)."""
    r = rules if isinstance(rules, CompareRules) else CompareRules.from_mapping(rules)
    if pred is None:
        return False, "prediction did not execute"
    if gold is None:
        return False, "gold did not execute"
    if pred.get("truncated") or gold.get("truncated"):
        return False, "truncated result"
    pc, prow = _as_frame(pred)
    gc, grow = _as_frame(gold)
    if len(pc) != len(gc):
        return False, f"column count {len(pc)} != {len(gc)}"
    if len(prow) != len(grow):
        return False, f"row count {len(prow)} != {len(grow)}"
    orders: list[Sequence[int]] = [list(range(len(pc)))]
    if r.allow_column_permutation and len(pc) > 1:
        if len(pc) <= 6:
            orders = [list(p) for p in permutations(range(len(pc)))]
        else:  # match columns by name when too wide to permute
            name_pos = {c: i for i, c in enumerate(pc)}
            if set(name_pos) == set(gc):
                orders = [[name_pos[c] for c in gc]]
    for order in orders:
        prow_o = _project(prow, order)
        if r.order_matters:
            if all(_rows_equal(a, b, r) for a, b in zip(prow_o, grow)):
                return True, "match"
        elif _multiset_equal(prow_o, grow, r):
            return True, "match"
    return False, "values differ"
