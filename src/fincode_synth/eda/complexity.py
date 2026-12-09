"""Structural complexity of a reference program (Phase 1F EDA).

Complexity is measured as an **operation count**: the number of occurrences of data-manipulation
operations in the reference code, found statically (the code is never executed).

SQL (``sqlparse`` lexer tokens; comments and whitespace ignored, keywords case-insensitive)

=================  ===========================================================================
operation          what is counted (one per occurrence)
=================  ===========================================================================
``join``           any keyword token ending in ``JOIN`` (``JOIN``, ``LEFT [OUTER] JOIN``, ``INNER
                   JOIN``, ``CROSS JOIN``, ``NATURAL JOIN`` …). Comma joins are *not* counted.
``where``          ``WHERE``
``group_by``       ``GROUP BY``
``having``         ``HAVING``
``order_by``       ``ORDER BY`` outside a window specification (``OVER (… ORDER BY …)`` is part of
                   the window function, not a separate sort)
``limit``          ``LIMIT``
``subquery``       ``(`` immediately followed by ``SELECT`` that is not a CTE body
``window``         ``OVER``
``cte``            a CTE body: ``AS (`` ``SELECT`` after a ``WITH`` keyword (one per CTE)
``case``           ``CASE``
``set_op``         ``UNION``, ``UNION ALL``, ``INTERSECT``, ``EXCEPT``
``aggregate``      a call of ``COUNT, SUM, AVG, MIN, MAX, TOTAL, GROUP_CONCAT`` (name followed by
                   ``(``); an aggregate used as a window function also counts as ``window``
=================  ===========================================================================

Python / Pandas (``ast``; unparseable code counts 0 and is reported by :func:`py_parses`)

* ``method:<name>`` – a call ``<expr>.<name>(...)`` where ``<name>`` is in :data:`PANDAS_METHODS`
  (DataFrame / Series / GroupBy / Resampler / Rolling methods that transform, filter, combine,
  reshape or aggregate data). Names that are also common methods of built-in ``str``/``list``/
  ``dict`` objects (``join, split, append, copy, index, items, get, strip, lower, upper …``) are
  deliberately excluded, except ``count`` and ``replace`` which are core Pandas operations.
* ``accessor:<name>`` – a call through the ``.str``, ``.dt`` or ``.cat`` accessor
  (``s.str.strip()``, ``s.dt.to_period('M')``).
* ``pd:<name>`` / ``np:<name>`` – a module-level call ``pd.<name>(...)`` with ``<name>`` in
  :data:`PD_FUNCTIONS`, or ``np.where`` / ``np.select`` (vectorised CASE). Calls on other modules
  (anything imported with ``import``, and standard-library names such as ``re``, ``math``,
  ``heapq``) are never counted, so ``re.sub`` or ``heapq.nlargest`` are not Pandas operations.
* ``mask`` – a boolean-mask subscript: ``X[cond]`` or ``X.loc[cond, ...]`` where ``cond`` is a
  comparison, a ``&``/``|``/``^`` combination, a ``~`` negation, a boolean operator, or a call of a
  predicate method (``isin, between, isna, notna, duplicated, str.contains`` …). A mask held in a
  variable (``df[m]``) cannot be recognised statically and is not counted.

The **operation count** is the sum over all counted operations. A task is **simple** when the
count is ≤ 2 and **multi-operation** when it is ≥ 3 (:data:`SIMPLE_MAX`). For plain Python
(MBPP) the Pandas operation count is close to zero by construction and is reported only for
completeness.
"""
from __future__ import annotations

import ast
import warnings
from collections import Counter
from functools import lru_cache

try:
    from sqlparse import tokens as _T
    from sqlparse.lexer import tokenize as _sql_tokenize
except Exception:  # pragma: no cover - sqlparse is pinned in requirements-phase1.txt
    _T = None
    _sql_tokenize = None

__all__ = [
    "PANDAS_METHODS", "PD_FUNCTIONS", "SIMPLE_MAX", "SQL_OPERATIONS", "complexity_class",
    "operation_count", "operations", "py_operations", "py_parses", "sql_operations",
]

SIMPLE_MAX = 2  # <= 2 operations: simple; >= 3: multi-operation

SQL_OPERATIONS = ("join", "where", "group_by", "having", "order_by", "limit", "subquery", "window",
                  "cte", "case", "set_op", "aggregate")
_SQL_AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX", "TOTAL", "GROUP_CONCAT"}
_SQL_SET_OPS = {"UNION", "UNION ALL", "INTERSECT", "EXCEPT"}

PANDAS_METHODS = frozenset("""
agg aggregate apply applymap map transform pipe assign astype between clip combine_first count
cumcount cummax cummin cumprod cumsum describe diff drop drop_duplicates dropna duplicated explode
ffill bfill fillna filter first last groupby head tail idxmax idxmin isin isna isnull notna notnull
nunique max mean median min mode nlargest nsmallest pct_change pivot pivot_table prod quantile
query rank reindex rename replace resample reset_index rolling expanding ewm round sample set_index
shift size sort_index sort_values stack unstack std sum unique value_counts var where mask melt
merge merge_asof join_asof interpolate abs all any nth corr cov to_period to_timestamp tz_localize
tz_convert floor ceil normalize add sub mul div truediv floordiv eq ne lt le gt ge set_axis
droplevel swaplevel crosstab get_dummies
""".split())
PD_FUNCTIONS = frozenset("""
merge merge_asof concat to_datetime to_numeric to_timedelta pivot_table crosstab cut qcut melt
get_dummies date_range period_range Grouper isna notna wide_to_long
""".split())
_NP_FUNCTIONS = frozenset({"where", "select"})
_ACCESSORS = frozenset({"str", "dt", "cat"})
_PREDICATE_METHODS = frozenset({"isin", "between", "isna", "isnull", "notna", "notnull", "duplicated",
                                "contains", "startswith", "endswith", "match", "fullmatch", "eq", "ne",
                                "lt", "le", "gt", "ge", "any", "all"})


# ------------------------------------------------------------------------------------------ SQL
@lru_cache(maxsize=100_000)
def _sql_counts(code: str) -> tuple[tuple[str, int], ...]:
    if _sql_tokenize is None:  # pragma: no cover
        return ()
    toks = [(tt, v) for tt, v in _sql_tokenize(code)
            if tt not in _T.Whitespace and tt not in _T.Comment and tt is not _T.Newline]
    c: Counter[str] = Counter()
    depth = 0
    window_depths: list[int] = []   # paren depth at which an OVER ( ... ) window spec was opened
    seen_with = False
    pending_over = False
    for i, (tt, v) in enumerate(toks):
        up = " ".join(v.upper().split())
        nxt = toks[i + 1] if i + 1 < len(toks) else (None, "")
        prev = toks[i - 1] if i > 0 else (None, "")
        if v == "(":
            depth += 1
            if pending_over:
                window_depths.append(depth)
                pending_over = False
            if nxt[0] is not None and nxt[0] in _T.Keyword.DML and nxt[1].upper() == "SELECT":
                if seen_with and prev[1].upper() == "AS":
                    c["cte"] += 1
                else:
                    c["subquery"] += 1
            continue
        if v == ")":
            if window_depths and window_depths[-1] == depth:
                window_depths.pop()
            depth -= 1
            continue
        pending_over = False
        if tt in _T.Keyword.CTE:
            seen_with = True
            continue
        if tt in _T.Keyword:
            if up.endswith("JOIN"):
                c["join"] += 1
            elif up == "WHERE":
                c["where"] += 1
            elif up == "GROUP BY":
                c["group_by"] += 1
            elif up == "HAVING":
                c["having"] += 1
            elif up == "ORDER BY":
                if not window_depths:
                    c["order_by"] += 1
            elif up == "LIMIT":
                c["limit"] += 1
            elif up == "OVER":
                c["window"] += 1
                pending_over = True
            elif up == "CASE":
                c["case"] += 1
            elif up in _SQL_SET_OPS:
                c["set_op"] += 1
            elif up in _SQL_AGGREGATES and nxt[1] == "(":
                c["aggregate"] += 1
            continue
        if tt in _T.Name and up in _SQL_AGGREGATES and nxt[1] == "(":
            c["aggregate"] += 1
    return tuple(sorted(c.items()))


def sql_operations(code: str) -> Counter[str]:
    """Operation occurrences in a SQL reference (see module docstring)."""
    return Counter(dict(_sql_counts(code)))


# --------------------------------------------------------------------------------------- Python
def _parse(code: str) -> ast.AST | None:
    """``ast.parse`` with SyntaxWarnings (invalid escapes in third-party snippets) silenced."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        try:
            return ast.parse(code)
        except (SyntaxError, ValueError):
            return None


@lru_cache(maxsize=100_000)
def py_parses(code: str) -> bool:
    """True when ``code`` parses with :func:`ast.parse`."""
    return _parse(code) is not None


# Standard-library / non-pandas modules whose functions share names with Pandas methods
# (``re.sub``, ``math.floor``, ``heapq.nlargest`` …); calls on them are never Pandas operations.
_NON_PANDAS_MODULES = frozenset("""
re math cmath os sys itertools functools collections heapq string statistics datetime json random
operator bisect copy decimal fractions time calendar array struct
""".split())


def _module_name(node: ast.AST) -> str | None:
    return node.id if isinstance(node, ast.Name) else None


def _imported_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.asname or a.name.split(".")[0])
    return names


def _is_mask(node: ast.AST) -> bool:
    if isinstance(node, (ast.Compare, ast.BoolOp)):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.BitAnd, ast.BitOr, ast.BitXor)):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Invert, ast.Not)):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr in _PREDICATE_METHODS
    return False


@lru_cache(maxsize=100_000)
def _py_counts(code: str) -> tuple[tuple[str, int], ...]:
    tree = _parse(code)
    if tree is None:
        return ()
    other_modules = (_imported_names(tree) | _NON_PANDAS_MODULES) - {"pd", "pandas", "np", "numpy"}
    c: Counter[str] = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr, recv = node.func.attr, node.func.value
            mod = _module_name(recv)
            if mod in ("pd", "pandas"):
                if attr in PD_FUNCTIONS:
                    c[f"pd:{attr}"] += 1
            elif mod in ("np", "numpy"):
                if attr in _NP_FUNCTIONS:
                    c[f"np:{attr}"] += 1
            elif mod in other_modules:
                continue
            elif isinstance(recv, ast.Attribute) and recv.attr in _ACCESSORS:
                c[f"accessor:{recv.attr}.{attr}"] += 1
            elif attr in PANDAS_METHODS:
                c[f"method:{attr}"] += 1
        elif isinstance(node, ast.Subscript):
            sl = node.slice
            first = sl.elts[0] if isinstance(sl, ast.Tuple) and sl.elts else sl
            if _is_mask(first):
                c["mask"] += 1
    return tuple(sorted(c.items()))


def py_operations(code: str) -> Counter[str]:
    """Operation occurrences in a Python/Pandas reference (see module docstring)."""
    return Counter(dict(_py_counts(code)))


# ------------------------------------------------------------------------------------- generic
def operations(code: str, language: str) -> Counter[str]:
    """Dispatch to :func:`sql_operations` (``language == "sql"``) or :func:`py_operations`."""
    return sql_operations(code) if language == "sql" else py_operations(code)


def operation_count(code: str, language: str) -> int:
    """Total number of operations (the complexity measure)."""
    return int(sum(operations(code, language).values()))


def complexity_class(n_ops: int) -> str:
    """``"simple"`` for ≤ :data:`SIMPLE_MAX` operations, ``"multi"`` otherwise."""
    return "simple" if n_ops <= SIMPLE_MAX else "multi"
