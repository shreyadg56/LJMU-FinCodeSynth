"""Static facts extracted from a v1 reference (SQL or Pandas) for the 1A rules.

The financial-semantics rules (:mod:`fincode_synth.audit.financial_rules`) and the schema
validity check are stated in terms of a small set of facts about a reference, extracted
**statically** (no execution):

``tables``
    fixture tables read: SQL ``FROM``/``JOIN`` targets; Python ``pd.read_csv("data/raw/csv/<t>.csv")``.
``aggregates``
    ``(function, column)`` pairs. SQL: ``SUM/AVG/MIN/MAX/COUNT`` (``COUNT_DISTINCT`` for
    ``COUNT(DISTINCT c)``; ``*`` for ``COUNT(*)``), looking through ``CAST(c AS …)`` and table
    aliases. Python: ``<frame>[cols].<f>()`` for ``f`` in sum/mean/min/max/count/nunique/median/
    quantile, ``.agg(name=(col, f))`` and ``pivot_table(values=col, aggfunc=f)``; a call on
    ``.isna()``/``.isnull()`` is recorded as ``("null_count", "*")``. Columns *derived* from
    other columns by assignment (``df["net"] = df["debit"] - df["credit"]``) are resolved to
    their source columns in ``aggregated_sources``.
``group_keys``
    SQL ``GROUP BY`` items (alias prefix removed); Python ``groupby(...)`` keys and
    ``pivot_table(index=…, columns=…)``.
``referenced_columns`` / ``created_columns``
    names the code reads vs. names it creates (aliases, renamed or assigned columns).
``date_literals`` / ``date_ranges``
    ISO dates in the code; ``BETWEEN 'a' AND 'b'`` (SQL) or ``.between(pd.Timestamp("a"),
    pd.Timestamp("b"))`` (Python).
``mentions_currency``
    the identifier/literal ``currency`` occurs in the code (grouping, filtering or converting).
``rounded_aggregates``
    SQL ``ROUND(<AGG>(CAST(c AS REAL)), dp)`` triples ``(AGG, c, dp)``.

These extractors are written for the closed set of v1 templates (single ``SELECT`` statements;
straight-line Pandas scripts). They are deliberately conservative and are unit-tested.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from functools import lru_cache

try:
    from sqlparse import tokens as _T
    from sqlparse.lexer import tokenize as _sql_tokenize
except Exception:  # pragma: no cover
    _T = None
    _sql_tokenize = None

__all__ = ["CodeFacts", "facts", "py_facts", "sql_facts"]

_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
_SQL_TABLE = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z_]\w*)(?:\s+(?:AS\s+)?([A-Za-z_]\w*))?", re.I)
_SQL_AGG = re.compile(
    r"\b(SUM|AVG|MIN|MAX|COUNT)\s*\(\s*(DISTINCT\s+)?(?:CAST\s*\(\s*)?(?:[A-Za-z_]\w*\.)?([A-Za-z_]\w*|\*)", re.I)
_SQL_GROUP = re.compile(r"\bGROUP\s+BY\s+(.*?)(?=\bHAVING\b|\bORDER\s+BY\b|\bLIMIT\b|;|$)", re.I | re.S)
_SQL_BETWEEN = re.compile(r"BETWEEN\s+'(\d{4}-\d{2}-\d{2})'\s+AND\s+'(\d{4}-\d{2}-\d{2})'", re.I)
_SQL_ROUND = re.compile(
    r"ROUND\(\s*(SUM|AVG)\(\s*CAST\(\s*(?:[A-Za-z_]\w*\.)?([A-Za-z_]\w*)\s+AS\s+REAL\s*\)\s*\)\s*,\s*(\d+)\s*\)", re.I)
_SQL_ALIAS = re.compile(r"\bAS\s+([A-Za-z_]\w*)", re.I)
_SQL_RESERVED_NOT_COLUMNS = {"REAL", "TEXT", "INTEGER"}
_PY_FILE = re.compile(r"data/raw/csv/([A-Za-z_]\w*)\.csv$")
_PY_AGG_METHODS = {"sum", "mean", "min", "max", "count", "nunique", "median", "quantile"}
_TABLE_KEYS_NOT_TABLES = {"SELECT", "WHERE"}


@dataclass(frozen=True)
class CodeFacts:
    language: str
    tables: tuple[str, ...] = ()
    aggregates: tuple[tuple[str, str], ...] = ()
    aggregated_sources: tuple[str, ...] = ()
    group_keys: tuple[str, ...] = ()
    referenced_columns: tuple[str, ...] = ()
    created_columns: tuple[str, ...] = ()
    date_literals: tuple[str, ...] = ()
    date_ranges: tuple[tuple[str, str], ...] = ()
    mentions_currency: bool = False
    rounded_aggregates: tuple[tuple[str, str, int], ...] = ()
    filter_columns: tuple[str, ...] = ()
    extra: dict = field(default_factory=dict, compare=False, hash=False)


# ------------------------------------------------------------------------------------- SQL
@lru_cache(maxsize=50_000)
def sql_facts(code: str) -> CodeFacts:
    """Facts for a single-statement SQL reference (see module docstring)."""
    tables: list[str] = []
    table_aliases: set[str] = set()
    for m in _SQL_TABLE.finditer(code):
        tables.append(m.group(1))
        al = m.group(2)
        if al and al.upper() not in {"WHERE", "JOIN", "ON", "GROUP", "ORDER", "LIMIT", "INNER", "LEFT", "RIGHT",
                                     "CROSS", "NATURAL", "FULL", "OUTER", "HAVING"}:
            table_aliases.add(al)
    aggs: list[tuple[str, str]] = []
    for m in _SQL_AGG.finditer(code):
        fn = m.group(1).upper()
        if fn == "COUNT" and m.group(2):
            fn = "COUNT_DISTINCT"
        aggs.append((fn, m.group(3)))
    groups: list[str] = []
    gm = _SQL_GROUP.search(code)
    if gm:
        for item in gm.group(1).split(","):
            item = item.strip()
            if item:
                groups.append(item.split(".")[-1])
    aliases = {m.group(1) for m in _SQL_ALIAS.finditer(code)} - _SQL_RESERVED_NOT_COLUMNS
    referenced: list[str] = []
    if _sql_tokenize is not None:
        toks = [(tt, v) for tt, v in _sql_tokenize(code) if tt not in _T.Whitespace and tt is not _T.Newline]
        for i, (tt, v) in enumerate(toks):
            if tt is not _T.Name:
                continue
            nxt = toks[i + 1][1] if i + 1 < len(toks) else ""
            if nxt == "(" or nxt == ".":
                continue  # function name or table alias qualifier
            if v in tables or v in table_aliases or v in aliases:
                continue
            referenced.append(v)
    where = re.search(r"\bWHERE\b(.*?)(?=\bGROUP\s+BY\b|\bORDER\s+BY\b|\bLIMIT\b|;|$)", code, re.I | re.S)
    filter_cols: list[str] = []
    if where:
        filter_cols = sorted({c for c in re.findall(r"(?:[A-Za-z_]\w*\.)?([A-Za-z_]\w*)", where.group(1))
                              if c in referenced})
    return CodeFacts(
        language="sql",
        tables=tuple(dict.fromkeys(tables)),
        aggregates=tuple(aggs),
        aggregated_sources=tuple(sorted({c for _, c in aggs if c != "*"})),
        group_keys=tuple(groups),
        referenced_columns=tuple(sorted(set(referenced))),
        created_columns=tuple(sorted(aliases)),
        date_literals=tuple(_ISO.findall(code)),
        date_ranges=tuple(_SQL_BETWEEN.findall(code)),
        mentions_currency=bool(re.search(r"\bcurrency\b", code)),
        rounded_aggregates=tuple((a.upper(), c, int(dp)) for a, c, dp in _SQL_ROUND.findall(code)),
        filter_columns=tuple(filter_cols),
    )


# ---------------------------------------------------------------------------------- Python
def _str_list(node: ast.AST | None) -> list[str]:
    """String constant(s) held by a node: ``"a"`` → ['a']; ``["a", "b"]`` → ['a', 'b']."""
    if node is None:
        return []
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def _subscript_cols(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Subscript):
        return _str_list(node.slice)
    return []


def _names_in(node: ast.AST) -> set[str]:
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Subscript):
            out.update(_subscript_cols(sub))
    return out


@lru_cache(maxsize=50_000)
def py_facts(code: str) -> CodeFacts:
    """Facts for a straight-line Pandas reference (see module docstring)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return CodeFacts(language="python", extra={"parse_error": True})
    tables: list[str] = []
    aggs: list[tuple[str, str]] = []
    groups: list[str] = []
    referenced: set[str] = set()
    created: set[str] = set()
    derived: dict[str, set[str]] = {}
    dates: list[str] = []
    ranges: list[tuple[str, str]] = []
    filters: set[str] = set()
    mentions_currency = False

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            m = _PY_FILE.search(node.value)
            if m:
                tables.append(m.group(1))
            if _ISO.fullmatch(node.value):
                dates.append(node.value)
            if node.value == "currency":
                mentions_currency = True
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Subscript):
                    for c in _subscript_cols(tgt):
                        created.add(c)
                        derived[c] = _names_in(node.value)
                elif isinstance(tgt, ast.Attribute) and tgt.attr == "columns":
                    created.add("<renamed columns>")
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            referenced.update(_subscript_cols(node))
            # boolean mask: frame.loc[frame["c"] > x] / frame[frame["c"] > x]
            sl = node.slice
            if isinstance(sl, ast.Tuple) and sl.elts:
                sl = sl.elts[0]
            if isinstance(sl, ast.Compare):
                filters.update(_names_in(sl))
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        meth = node.func.attr
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        if meth == "groupby" and node.args:
            groups.extend(_str_list(node.args[0]))
        elif meth == "pivot_table":
            groups.extend(_str_list(kw.get("index")) + _str_list(kw.get("columns")))
            vals = _str_list(kw.get("values"))
            fn = _str_list(kw.get("aggfunc")) or ["mean"]
            for v in vals:
                aggs.append((fn[0], v))
                referenced.add(v)
        elif meth == "agg":
            for name, val in kw.items():
                created.add(name)
                if isinstance(val, ast.Tuple) and len(val.elts) == 2:
                    col, fn = _str_list(val.elts[0]), _str_list(val.elts[1])
                    if col and fn:
                        aggs.append((fn[0], col[0]))
                        referenced.add(col[0])
        elif meth in _PY_AGG_METHODS:
            target = node.func.value
            if isinstance(target, ast.Subscript):
                for c in _subscript_cols(target):
                    aggs.append((meth, c))
            elif (isinstance(target, ast.Call) and isinstance(target.func, ast.Attribute)
                  and target.func.attr in {"isna", "isnull"}):
                aggs.append(("null_count", "*"))
            else:
                aggs.append((meth, "*"))
        elif meth == "rename":
            mapping = kw.get("columns")
            if isinstance(mapping, ast.Dict):
                for v in mapping.values:
                    created.update(_str_list(v))
        elif meth == "between":
            ts = [a.args[0].value for a in node.args if isinstance(a, ast.Call) and a.args
                  and isinstance(a.args[0], ast.Constant) and isinstance(a.args[0].value, str)]
            if len(ts) == 2:
                ranges.append((ts[0], ts[1]))
            filters.update(_subscript_cols(node.func.value))
        elif meth == "nlargest" and len(node.args) >= 2:
            referenced.update(_str_list(node.args[1]))
        elif meth == "sort_values" and node.args:
            referenced.update(_str_list(node.args[0]))
        for k in ("subset", "on", "parse_dates", "values", "index", "columns"):
            if k in kw and meth != "rename":
                referenced.update(_str_list(kw[k]))
        if meth == "dropna":
            filters.update(_str_list(kw.get("subset")))

    def resolve(col: str, seen: frozenset[str] = frozenset()) -> set[str]:
        if col in derived and col not in seen:
            out: set[str] = set()
            for s in derived[col]:
                out |= resolve(s, seen | {col})
            return out or {col}
        return {col}

    sources: set[str] = set()
    for _, c in aggs:
        if c != "*":
            sources |= resolve(c)
    return CodeFacts(
        language="python",
        tables=tuple(dict.fromkeys(tables)),
        aggregates=tuple(aggs),
        aggregated_sources=tuple(sorted(sources)),
        group_keys=tuple(groups),
        referenced_columns=tuple(sorted(referenced)),
        created_columns=tuple(sorted(created)),
        date_literals=tuple(dates),
        date_ranges=tuple(ranges),
        mentions_currency=mentions_currency,
        rounded_aggregates=(),
        filter_columns=tuple(sorted(filters)),
    )


def facts(code: str, language: str) -> CodeFacts:
    """Dispatch to :func:`sql_facts` or :func:`py_facts`."""
    return sql_facts(code) if language == "sql" else py_facts(code)
