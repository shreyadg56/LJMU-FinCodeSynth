"""Shared helpers for the SQL benchmark sources of deliverable 1B (FINCH, Spider, BIRD, BookSQL).

Everything here is source-agnostic and deterministic:

* **SQL feature profile** (:func:`sql_features`) – a single pass over the ``sqlparse`` lexer
  tokens with parenthesis-depth tracking. It counts joins (explicit ``JOIN`` and comma joins in
  ``FROM``), ``WHERE``/``GROUP BY``/``HAVING``/``ORDER BY``/``LIMIT``, aggregate calls, nested
  ``SELECT`` sub-queries, set operations, ``DISTINCT``, ``CASE``, window functions, CTEs, ``LIKE``,
  date functions and *time-relative* expressions (``CURRENT_DATE``, ``'now'``) whose result depends
  on the execution date.
* **Difficulty** – Spider's official hardness rule (``evaluation.py`` ``eval_hardness``,
  Yu et al., 2018) re-implemented over the parsed ``sql`` dicts shipped with Spider
  (:func:`spider_hardness`, exact), and a token-level approximation of the same rule for sources
  without parsed SQL (:func:`approx_hardness`). Mapping: easy → basic, medium → intermediate,
  hard/extra → advanced (:data:`HARDNESS_TO_DIFFICULTY`).
* **Task labels** – :func:`classify_task` derives ``task_type`` (fine-grained) and
  ``task_category`` (schema enum) from the feature profile.
* **Schemas** – :func:`schema_from_sqlite` introspects a database with ``PRAGMA`` (read-only,
  immutable URI; the file is parsed as data only); :func:`schema_from_declared` builds the same v2
  ``schema`` block from a declared schema (FINCH YAML / Spider ``tables.json``) when the database
  file is not available. :func:`build_schema_only_db` materialises a declared schema as an *empty*
  SQLite database so that gold SQL can still be checked for syntax and name resolution with
  ``EXPLAIN`` (``execution.sql_runner.explain_ok``) without any data.
* **Gold validation** – :func:`validate_queries` runs, per query, ``EXPLAIN`` on the real database
  (or the schema-only database) and, when the real database exists, the gold query itself through
  the read-only sandbox ``execution.sql_runner.run_sql``. Work is spread over a process pool; each
  worker opens its own read-only connection per query.
* **Records** – :func:`build_record` assembles a unified v2 record (``configs/record_schema_v2.json``).
* **Overlap** – exact-key grouping and MinHash near-duplicates (``common.minhash``).
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import sqlite3
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Callable, Hashable, Iterable, Mapping, Sequence

from ..common import minhash
from ..common.env import repo_root
from ..common.io import canonical_json
from ..common.keys import record_keys
from ..common.normalize import intent_norm, sql_norm

try:
    from sqlparse import tokens as T
    from sqlparse.lexer import tokenize as _sql_tokenize
except Exception:  # pragma: no cover - sqlparse is a Phase 1 requirement
    T = None
    _sql_tokenize = None

__all__ = [
    "DATASET_VERSION", "GENERATOR_VERSION", "HARDNESS_TO_DIFFICULTY", "ROOT", "approx_hardness",
    "build_record", "build_schema_only_db", "classify_sql_error", "classify_task", "has_cjk",
    "exact_groups", "length_stats", "near_duplicate_groups", "rel", "result_digest", "sample_stratified",
    "schema_from_declared", "schema_from_sqlite", "spider_hardness", "sql_features", "sql_key_ci",
    "sql_string_literals", "validate_queries",
]

ROOT = repo_root()
DATASET_VERSION = "2.0.0"
GENERATOR_VERSION = "1.0.0"
HARDNESS_TO_DIFFICULTY = {"easy": "basic", "medium": "intermediate", "hard": "advanced", "extra": "advanced"}

_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿　-〿＀-￯]")
_AGG = {"COUNT", "SUM", "AVG", "MIN", "MAX", "TOTAL", "GROUP_CONCAT"}
_DATE_FN = {"STRFTIME", "DATE", "DATETIME", "JULIANDAY", "TIME", "UNIXEPOCH"}
_NOW_KW = {"CURRENT_DATE", "CURRENT_TIMESTAMP", "CURRENT_TIME"}
_CLAUSES = {"SELECT", "FROM", "WHERE", "GROUP BY", "HAVING", "ORDER BY", "LIMIT"}
_SET_OPS = {"UNION", "UNION ALL", "INTERSECT", "EXCEPT"}
_LIKE = re.compile(r"^(NOT\s+)?(LIKE|ILIKE|GLOB)$")


def rel(path: str | Path) -> str:
    """Path relative to the repository root (POSIX), or the absolute path when outside it."""
    p = Path(path).resolve()
    return p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else p.as_posix()


def has_cjk(text: str) -> bool:
    """True when ``text`` contains CJK ideographs or CJK/full-width punctuation."""
    return bool(_CJK.search(text or ""))


# ------------------------------------------------------------------------------- SQL features
def _lex(code: str) -> list[tuple[Any, str]]:
    return [(tt, v) for tt, v in _sql_tokenize(code)
            if tt not in T.Whitespace and tt not in T.Comment and tt is not T.Newline]


def _kw(tt: Any, v: str) -> str | None:
    """Upper-cased, whitespace-collapsed keyword text, or ``None`` for non-keywords."""
    if tt in T.Keyword:
        return re.sub(r"\s+", " ", v.upper())
    return None


def sql_string_literals(code: str) -> list[str]:
    """Single-quoted string literals (and double-quoted tokens, which SQLite accepts as string
    literals when they do not resolve to a column) in source order, quotes included."""
    if _sql_tokenize is None:  # pragma: no cover
        return re.findall(r"'(?:[^']|'')*'", code)
    return [v for tt, v in _lex(code) if tt in T.Literal.String or (tt in T.String.Symbol and v.startswith('"'))]


def sql_features(code: str) -> dict[str, Any]:
    """Token-level feature profile of one SQL statement (see module docstring).

    ``outer_*`` fields describe the first top-level ``SELECT`` only (before any set operation),
    mirroring how Spider's hardness rule treats the main query; all other counts span the whole
    statement, sub-queries included.
    """
    toks = _lex(code)
    f: dict[str, Any] = {
        "n_tokens": len(toks), "n_select": 0, "n_subqueries": 0, "n_direct_nested": 0, "n_from_subqueries": 0,
        "n_joins": 0, "n_comma_joins": 0, "has_where": False, "has_group_by": False, "has_having": False,
        "has_order_by": False, "has_limit": False, "n_aggregates": 0, "n_set_ops": 0, "has_distinct": False,
        "has_case": False, "has_window": False, "has_cte": False, "n_like": 0, "n_or": 0, "has_between": False,
        "has_in": False, "has_exists": False, "has_date_fn": False, "has_cast": False, "time_relative": False,
        "n_string_literals": 0, "n_numeric_literals": 0,
        "outer_select_cols": 0, "outer_where_conds": 0, "outer_group_cols": 0, "outer_tables": 0,
        "outer_or": 0, "outer_like": 0, "outer_aggregates": 0, "outer_not": 0, "outer_set_ops": 0,
        "outer_has_where": False, "outer_has_group_by": False, "outer_has_order_by": False, "outer_has_limit": False,
    }
    # frame per parenthesis level: clause currently open, whether it is a sub-query, etc.
    stack: list[dict[str, Any]] = [{"clause": None, "select": True, "parent_clause": None}]
    first_part = True
    between_pending = 0
    for i, (tt, v) in enumerate(toks):
        nxt = toks[i + 1][1] if i + 1 < len(toks) else ""
        up = v.upper()
        kw = _kw(tt, v)
        depth = len(stack) - 1
        fr = stack[-1]
        outer = depth == 0 and first_part
        if v == "(":
            stack.append({"clause": None, "select": False, "parent_clause": fr["clause"]})
            continue
        if v == ")":
            if len(stack) > 1:
                stack.pop()
            continue
        if tt in T.Literal.String or (tt in T.String.Symbol and v.startswith('"')):
            f["n_string_literals"] += 1
            if up in ("'NOW'", '"NOW"'):
                f["time_relative"] = True
            continue
        if tt in T.Literal.Number:
            f["n_numeric_literals"] += 1
            continue
        if kw == "WITH" and i == 0:
            f["has_cte"] = True
        if kw == "SELECT":
            f["n_select"] += 1
            if depth > 0 and not fr["select"]:
                fr["select"] = True
                f["n_subqueries"] += 1
                if depth == 1 and first_part and fr["parent_clause"] in ("WHERE", "HAVING"):
                    f["n_direct_nested"] += 1
                if fr["parent_clause"] == "FROM":
                    f["n_from_subqueries"] += 1
            fr["clause"] = "SELECT"
            if outer:
                f["outer_select_cols"] = 1
            continue
        if kw in _SET_OPS:
            f["n_set_ops"] += 1
            if depth == 0:
                f["outer_set_ops"] += 1
                first_part = False
            fr["clause"] = None
            continue
        if kw in _CLAUSES:
            fr["clause"] = kw
            if kw == "WHERE":
                f["has_where"] = True
                if outer:
                    f["outer_has_where"] = True
                    f["outer_where_conds"] = 1
            elif kw == "GROUP BY":
                f["has_group_by"] = True
                if outer:
                    f["outer_has_group_by"] = True
                    f["outer_group_cols"] = 1
            elif kw == "HAVING":
                f["has_having"] = True
            elif kw == "ORDER BY":
                f["has_order_by"] = True
                if outer:
                    f["outer_has_order_by"] = True
            elif kw == "LIMIT":
                f["has_limit"] = True
                if outer:
                    f["outer_has_limit"] = True
            elif kw == "FROM" and outer:
                f["outer_tables"] = 1
            continue
        if kw is not None and kw.endswith("JOIN"):
            f["n_joins"] += 1
            if outer:
                f["outer_tables"] += 1
            continue
        if v == ",":
            if fr["clause"] == "FROM":
                f["n_comma_joins"] += 1
                if outer:
                    f["outer_tables"] += 1
            if outer and fr["clause"] == "SELECT":
                f["outer_select_cols"] += 1
            if outer and fr["clause"] == "GROUP BY":
                f["outer_group_cols"] += 1
            continue
        like = _LIKE.match(up) if (tt in T.Operator.Comparison or kw is not None) else None
        if like:  # sqlparse lexes (NOT) LIKE as a comparison operator
            f["n_like"] += 1
            if outer:
                f["outer_like"] += 1
                if like.group(1) and fr["clause"] in ("WHERE", "HAVING"):
                    f["outer_not"] += 1
        elif kw == "NOT":
            if outer and fr["clause"] in ("WHERE", "HAVING"):
                f["outer_not"] += 1
        elif kw == "DISTINCT":
            f["has_distinct"] = True
        elif kw == "CASE":
            f["has_case"] = True
        elif kw == "OVER" and nxt == "(":
            f["has_window"] = True
        elif kw == "BETWEEN":
            f["has_between"] = True
            between_pending += 1
        elif kw == "AND":
            if between_pending:
                between_pending -= 1
            elif outer and fr["clause"] == "WHERE":
                f["outer_where_conds"] += 1
        elif kw == "OR":
            f["n_or"] += 1
            if outer:
                f["outer_or"] += 1
                if fr["clause"] == "WHERE":
                    f["outer_where_conds"] += 1
        elif kw == "IN":
            f["has_in"] = True
        elif kw == "EXISTS":
            f["has_exists"] = True
        elif kw in _NOW_KW:
            f["time_relative"] = True
        if nxt == "(":
            if up in _AGG:
                f["n_aggregates"] += 1
                if outer:
                    f["outer_aggregates"] += 1
            elif up in _DATE_FN:
                f["has_date_fn"] = True
            elif up == "CAST":
                f["has_cast"] = True
    f["has_join"] = bool(f["n_joins"] or f["n_comma_joins"])
    f["has_aggregate"] = bool(f["n_aggregates"])
    f["has_nested"] = bool(f["n_subqueries"])
    f["has_set_op"] = bool(f["n_set_ops"])
    f["has_like"] = bool(f["n_like"])
    f["has_or"] = bool(f["n_or"])
    f["outer_tables"] = max(f["outer_tables"], 1 if f["n_select"] else 0)
    return f


def approx_hardness(f: Mapping[str, Any]) -> str:
    """Spider ``eval_hardness`` evaluated on token-level counts (an approximation for sources
    without Spider's parsed ``sql`` dict). Component 1 = WHERE + GROUP BY + ORDER BY + LIMIT +
    (tables − 1) + ORs + LIKEs of the main query; component 2 = top-level set operations + sub-queries
    nested directly in the main query's WHERE/HAVING; others = (aggregates > 1) + (select columns > 1)
    + (where conditions > 1) + (group-by columns > 1). As in Spider's ``count_agg`` over condition
    units, a negated condition (``NOT IN``, ``NOT LIKE`` …) in the main query counts towards the
    aggregate total. Agreement with the exact rule on Spider is reported by the Spider profile."""
    comp1 = (int(f["outer_has_where"]) + int(f["outer_has_group_by"]) + int(f["outer_has_order_by"])
             + int(f["outer_has_limit"]) + max(f["outer_tables"] - 1, 0) + f["outer_or"] + f["outer_like"])
    comp2 = f["outer_set_ops"] + f["n_direct_nested"]
    others = (int(f["outer_aggregates"] + f["outer_not"] > 1) + int(f["outer_select_cols"] > 1)
              + int(f["outer_where_conds"] > 1) + int(f["outer_group_cols"] > 1))
    return _hardness(comp1, comp2, others)


def _hardness(c1: int, c2: int, ot: int) -> str:
    if c1 <= 1 and ot == 0 and c2 == 0:
        return "easy"
    if (ot <= 2 and c1 <= 1 and c2 == 0) or (c1 <= 2 and ot < 2 and c2 == 0):
        return "medium"
    if (ot > 2 and c1 <= 2 and c2 == 0) or (2 < c1 <= 3 and ot <= 2 and c2 == 0) or (c1 <= 1 and ot == 0 and c2 <= 1):
        return "hard"
    return "extra"


# Spider evaluation.py constants (Yu et al., 2018; Apache-2.0 code, re-implemented here).
_WHERE_LIKE = 9  # WHERE_OPS.index('like')


def _has_agg(unit: Sequence[Any]) -> bool:
    return bool(unit) and unit[0] not in (0, False)


def _count_agg(units: Iterable[Sequence[Any]]) -> int:
    return sum(1 for u in units if _has_agg(u))


def spider_hardness(sql: Mapping[str, Any]) -> str:
    """Spider's official hardness label from the parsed ``sql`` dict in ``train_spider.json`` /
    ``dev.json`` (exact re-implementation of ``Evaluator.eval_hardness``, including its quirks)."""
    frm, where, having = sql["from"], sql["where"], sql["having"]
    conds = frm["conds"][::2] + where[::2] + having[::2]
    comp1 = int(len(where) > 0) + int(len(sql["groupBy"]) > 0) + int(len(sql["orderBy"]) > 0) + int(sql["limit"] is not None)
    if len(frm["table_units"]) > 0:
        comp1 += len(frm["table_units"]) - 1
    comp1 += sum(1 for t in frm["conds"][1::2] + where[1::2] + having[1::2] if t == "or")
    comp1 += sum(1 for c in conds if c[1] == _WHERE_LIKE)
    nested = [c[3] for c in conds if isinstance(c[3], dict)] + [c[4] for c in conds if isinstance(c[4], dict)]
    nested += [sql[k] for k in ("intersect", "except", "union") if sql.get(k) is not None]
    comp2 = len(nested)
    agg = _count_agg(sql["select"][1]) + _count_agg(where[::2]) + _count_agg(sql["groupBy"])
    if len(sql["orderBy"]) > 0:
        agg += _count_agg([u[1] for u in sql["orderBy"][1] if u[1]] + [u[2] for u in sql["orderBy"][1] if u[2]])
    agg += _count_agg(having)
    others = int(agg > 1) + int(len(sql["select"][1]) > 1) + int(len(where) > 1) + int(len(sql["groupBy"]) > 1)
    return _hardness(comp1, comp2, others)


def classify_task(f: Mapping[str, Any]) -> tuple[str, str]:
    """``(task_type, task_category)`` from a feature profile.

    task_type (first match): set_operation, nested_subquery, window_function,
    grouped_aggregation_having, grouped_aggregation, scalar_aggregation, top_n, join_lookup,
    filter_select, projection; suffix ``+join`` when the query also joins tables.
    task_category: aggregation (any aggregate or GROUP BY) > joining (any join) > filtering (WHERE,
    ORDER BY/LIMIT, DISTINCT, set operation or sub-query) > loading (plain projection).
    """
    if f["n_set_ops"]:
        tt = "set_operation"
    elif f["n_subqueries"]:
        tt = "nested_subquery"
    elif f["has_window"]:
        tt = "window_function"
    elif f["has_group_by"] and f["has_having"]:
        tt = "grouped_aggregation_having"
    elif f["has_group_by"]:
        tt = "grouped_aggregation"
    elif f["n_aggregates"]:
        tt = "scalar_aggregation"
    elif f["has_order_by"] and f["has_limit"]:
        tt = "top_n"
    elif f["has_join"]:
        tt = "join_lookup"
    elif f["has_where"]:
        tt = "filter_select"
    else:
        tt = "projection"
    if f["has_join"] and tt != "join_lookup":
        tt += "+join"
    if f["n_aggregates"] or f["has_group_by"]:
        cat = "aggregation"
    elif f["has_join"]:
        cat = "joining"
    elif f["has_where"] or f["has_order_by"] or f["has_limit"] or f["has_distinct"] or f["n_set_ops"] or f["n_subqueries"]:
        cat = "filtering"
    else:
        cat = "loading"
    return tt, cat


def sql_key_ci(code: str) -> str:
    """Case- and spacing-insensitive SQL key: the ``sqlparse`` token values (whitespace, comments
    and a trailing ``;`` dropped) lower-cased and joined by one space, with double quotes mapped to
    single quotes. Used only for *overlap* analysis across sources that changed letter case or
    spacing (FINCH lower-cases its SQL); never used as a training key."""
    if _sql_tokenize is None:  # pragma: no cover
        return sql_norm(code).lower().replace('"', "'")
    toks = [v for _, v in _lex(code)]
    while toks and toks[-1] == ";":
        toks.pop()
    return " ".join(toks).lower().replace('"', "'")


# ------------------------------------------------------------------------------------ schemas
_LOGICAL = (("INT", "integer"), ("CHAR", "text"), ("CLOB", "text"), ("TEXT", "text"), ("BOOL", "boolean"),
            ("DATE", "date"), ("TIME", "date"), ("REAL", "decimal"), ("FLOA", "decimal"), ("DOUB", "decimal"),
            ("DEC", "decimal"), ("NUM", "decimal"), ("MONEY", "decimal"))


def logical_type(declared: str) -> str | None:
    """Logical type from a declared SQLite type (affinity-style substring rules); ``None`` = unknown."""
    up = (declared or "").upper()
    for needle, lt in _LOGICAL:
        if needle in up:
            return lt
    return None


def _column(name: str, declared: str, *, pk: bool, nullable: bool, fk: str | None) -> dict[str, Any]:
    return {"name": name, "type": declared or "ANY", "logical_type": logical_type(declared), "description": "",
            "unit": None, "nullable": nullable, "primary_key": pk, "foreign_key": fk, "allowed_values": None,
            "additivity": None}


def schema_from_declared(db_id: str, tables: Sequence[Mapping[str, Any]], *, schema_source: str,
                         schema_id: str | None = None) -> dict[str, Any]:
    """v2 ``schema`` block from a declared schema.

    ``tables``: ``[{"name", "columns": [{"name", "type", "pk"}], "fks": [{"column", "ref_table",
    "ref_column"}]}]``. An empty declared type becomes ``ANY`` (SQLite's untyped column).
    """
    out_tables, joins = [], []
    for t in tables:
        if t["name"].lower().startswith("sqlite_"):  # internal tables (e.g. sqlite_sequence), as in PRAGMA introspection
            continue
        fk_map = {}
        for fk in t.get("fks") or []:
            target = f"{fk['ref_table']}.{fk['ref_column']}" if fk.get("ref_column") else None
            fk_map.setdefault(fk["column"].lower(), target)
            if target:
                joins.append({"left": f"{t['name']}.{fk['column']}", "right": target, "cardinality": "many_to_one"})
        cols = [_column(c["name"], c.get("type") or "", pk=bool(c.get("pk")), nullable=not c.get("pk"),
                        fk=fk_map.get(c["name"].lower())) for c in t["columns"]]
        out_tables.append({"name": t["name"], "description": "", "columns": cols})
    seen, uniq = set(), []
    for j in joins:
        k = (j["left"].lower(), j["right"].lower())
        if k not in seen:
            seen.add(k)
            uniq.append(j)
    return {"schema_id": schema_id or db_id, "db_id": db_id, "tables": out_tables, "joins": uniq,
            "business_context": {"reporting_currency": None, "as_of_date": None, "fiscal_year_start_month": None,
                                 "rule_ids": []},
            "schema_source": schema_source}


def _ro_connect(db_path: str | Path) -> sqlite3.Connection:
    uri = f"file:{Path(db_path).resolve().as_posix()}?mode=ro&immutable=1"
    return sqlite3.connect(uri, uri=True)


def schema_from_sqlite(db_path: str | Path, db_id: str, *, schema_id: str | None = None,
                       count_rows: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
    """Introspect a SQLite database (``PRAGMA table_info`` / ``foreign_key_list``) into a v2 schema
    block plus DB statistics (tables, columns, foreign keys, rows per table). Opened read-only and
    immutable; nothing in the file is executed."""
    con = _ro_connect(db_path)
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        tables, stats_rows = [], {}
        n_fk = 0
        for n in names:
            q = n.replace('"', '""')
            info = con.execute(f'PRAGMA table_info("{q}")').fetchall()
            fks = con.execute(f'PRAGMA foreign_key_list("{q}")').fetchall()
            fk_list = []
            for fk in fks:  # (id, seq, table, from, to, on_update, on_delete, match)
                ref_col = fk[4]
                if ref_col is None:  # implicit reference to the parent's primary key
                    pinfo = con.execute(f'PRAGMA table_info("{fk[2].replace(chr(34), chr(34) * 2)}")').fetchall()
                    pks = [r[1] for r in sorted(pinfo, key=lambda r: r[5]) if r[5]]
                    ref_col = pks[fk[1]] if fk[1] < len(pks) else None
                fk_list.append({"column": fk[3], "ref_table": fk[2], "ref_column": ref_col})
            n_fk += len(fks)
            cols = [{"name": r[1], "type": r[2] or "", "pk": bool(r[5]), "notnull": bool(r[3])} for r in info]
            tables.append({"name": n, "columns": cols, "fks": fk_list})
            if count_rows:
                stats_rows[n] = con.execute(f'SELECT COUNT(*) FROM "{q}"').fetchone()[0]
    finally:
        con.close()
    schema = schema_from_declared(db_id, tables, schema_source="sqlite_pragma", schema_id=schema_id)
    for t_decl, t_out in zip(tables, schema["tables"]):
        for c_decl, c_out in zip(t_decl["columns"], t_out["columns"]):
            c_out["nullable"] = not (c_decl["notnull"] or c_decl["pk"])
    stats = {"tables": len(tables), "columns": sum(len(t["columns"]) for t in tables), "foreign_keys": n_fk,
             "rows_total": sum(stats_rows.values()) if count_rows else None, "rows_per_table": stats_rows or None}
    return schema, stats


def declared_stats(tables: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {"tables": len(tables), "columns": sum(len(t["columns"]) for t in tables),
            "foreign_keys": sum(len(t.get("fks") or []) for t in tables), "rows_total": None, "rows_per_table": None}


def build_schema_only_db(tables: Sequence[Mapping[str, Any]], out_path: str | Path) -> Path:
    """Create an empty SQLite database with the declared tables/columns (no constraints, no data).

    Used to check gold SQL with ``EXPLAIN`` (syntax + table/column name resolution) when the real
    database is unavailable. Built locally from metadata; written atomically.
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    try:
        for t in tables:
            if t["name"].lower().startswith("sqlite_"):
                continue
            seen: set[str] = set()
            cols = []
            for c in t["columns"]:
                if c["name"].lower() in seen:
                    continue
                seen.add(c["name"].lower())
                typ = re.sub(r"[^A-Za-z0-9_(), ]", "", c.get("type") or "")
                cols.append(f'"{c["name"].replace(chr(34), chr(34) * 2)}" {typ}'.rstrip())
            con.execute(f'CREATE TABLE "{t["name"].replace(chr(34), chr(34) * 2)}" ({", ".join(cols)})')
        con.commit()
    finally:
        con.close()
    tmp.replace(out)
    return out


# ------------------------------------------------------------------------------- validation
def classify_sql_error(msg: str | None) -> str | None:
    """Coarse error class for an SQLite error message."""
    if not msg:
        return None
    m = msg.lower()
    for needle, cls in (("no such column", "no_such_column"), ("no such table", "no_such_table"),
                        ("syntax error", "syntax_error"), ("no such function", "no_such_function"),
                        ("ambiguous column", "ambiguous_column"), ("interrupted", "timeout"),
                        ("not authorized", "not_authorized"), ("misuse of aggregate", "aggregate_misuse"),
                        ("wrong number of arguments", "wrong_arg_count"), ("incomplete input", "syntax_error"),
                        ("unrecognized token", "syntax_error"), ("database not found", "db_missing"),
                        ("one statement at a time", "multi_statement")):
        if needle in m:
            return cls
    return "other"


def result_digest(res: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """``{row_count, n_columns, truncated, sha256, sha256_ordered}`` of a canonical result: SHA-256
    over the canonical JSON rows sorted (multiset digest) and in returned order."""
    if not res:
        return None
    rows = [canonical_json(r) for r in res.get("rows") or []]
    return {"row_count": len(rows), "n_columns": len(res.get("columns") or []), "truncated": bool(res.get("truncated")),
            "sha256": hashlib.sha256("\n".join(sorted(rows)).encode("utf-8")).hexdigest(),
            "sha256_ordered": hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()}


def _degenerate(res: Mapping[str, Any] | None) -> bool:
    from ..tasks.build import is_degenerate  # lead-owned definition (empty / all-null / all-zero)

    return is_degenerate(res)


def _validate_job(job: tuple[Any, ...]) -> dict[str, Any]:
    """Worker: EXPLAIN (real DB if present, else schema-only DB) and, if the real DB exists and
    ``execute`` is set, run the gold query read-only. Top-level so it pickles under ``spawn``."""
    from ..execution.sql_runner import explain_ok, run_sql

    key, code, real_db, schema_db, execute, timeout_s, max_rows = job
    real_ok = bool(real_db) and Path(real_db).exists()
    db = real_db if real_ok else schema_db
    out: dict[str, Any] = {"key": key, "explain_db": "real" if real_ok else ("schema_only" if schema_db else None)}
    if db is None:
        out.update(explain_ok=None, explain_error="no database or schema", explain_error_class="db_missing",
                   exec_ok=None)
        return out
    ok, err = explain_ok(code, db, timeout_s=timeout_s)
    out.update(explain_ok=ok, explain_error=err, explain_error_class=classify_sql_error(err))
    if ok and real_ok and execute:
        run = run_sql(code, real_db, timeout_s=timeout_s, max_rows=max_rows)
        out.update(exec_ok=run.ok, exec_error=run.error, exec_error_class=classify_sql_error(run.error) if run.error else None,
                   exec_error_type=run.error_type, elapsed_s=run.elapsed_s, digest=result_digest(run.result),
                   truncated=run.truncated, degenerate=_degenerate(run.result) if run.ok else None)
    else:
        out["exec_ok"] = None
    return out


def validate_queries(jobs: Sequence[tuple[Any, ...]], *, processes: int | None = None, chunksize: int = 64,
                     progress: Callable[[int, int], None] | None = None) -> dict[Any, dict[str, Any]]:
    """Run :func:`_validate_job` over ``jobs`` = ``(key, sql, real_db, schema_db, execute, timeout_s,
    max_rows)`` with a process pool (``processes=1`` runs in-process, used by the tests)."""
    out: dict[Any, dict[str, Any]] = {}
    if processes == 1 or len(jobs) < 2:
        for i, j in enumerate(jobs):
            r = _validate_job(j)
            out[r["key"]] = r
            if progress and i % 5000 == 0:
                progress(i, len(jobs))
        return out
    n = processes or max(1, min(8, (os.cpu_count() or 2) - 1))
    with ProcessPoolExecutor(max_workers=n) as ex:
        for i, r in enumerate(ex.map(_validate_job, jobs, chunksize=chunksize)):
            out[r["key"]] = r
            if progress and i % 5000 == 0:
                progress(i, len(jobs))
    return out


def sample_stratified(items: Sequence[Mapping[str, Any]], key: Callable[[Mapping[str, Any]], Hashable],
                      n: int, seed: int) -> list[Mapping[str, Any]]:
    """Seeded stratified sample of ``n`` items, allocating proportionally to strata (largest
    remainder) and sampling within each stratum with ``random.Random(seed)``."""
    if n >= len(items):
        return list(items)
    strata: dict[Hashable, list[Mapping[str, Any]]] = defaultdict(list)
    for it in items:
        strata[key(it)].append(it)
    total = len(items)
    quotas = {k: n * len(v) / total for k, v in strata.items()}
    alloc = {k: int(q) for k, q in quotas.items()}
    for k in sorted(quotas, key=lambda k: (-(quotas[k] - alloc[k]), str(k)))[: n - sum(alloc.values())]:
        alloc[k] += 1
    rng = random.Random(seed)
    out: list[Mapping[str, Any]] = []
    for k in sorted(strata, key=str):
        out.extend(rng.sample(strata[k], alloc[k]))
    return out


# ------------------------------------------------------------------------------------ records
def build_record(*, src_code: str, domain: str, local_id: str, corpus: str, template_family_id: str,
                 task_type: str, task_category: str, difficulty: str, source: Mapping[str, Any], question: str,
                 schema: Mapping[str, Any], sql: str, fixture_id: str, expected_digest: Mapping[str, Any] | None,
                 validation: Mapping[str, Any], generator: str, transformations: Sequence[str],
                 order_matters: bool) -> dict[str, Any]:
    """Assemble one v2 record (``configs/record_schema_v2.json``). Benchmark records carry
    ``ground_truth = gold_execution`` (the weakest evidence level, DESIGN.md §6) and no inline
    expected rows: ``expected`` is ``null`` and the test's ``expected_digest`` holds the row count
    and SHA-256 of the gold result when the database was available."""
    family = f"FCS2-{src_code}-{domain.upper()}-{local_id}"
    rec: dict[str, Any] = {
        "task_id": f"{family}-01-SQL",
        "task_family_id": family,
        "template_family_id": template_family_id,
        "dataset_version": DATASET_VERSION,
        "corpus": corpus,
        "language": "sql",
        "dialect": "sqlite",
        "domain": domain,
        "task_type": task_type,
        "task_category": task_category,
        "difficulty": difficulty,
        "source": {"data_origin": "benchmark", **source},
        "intent": {"text": question, "style": "formal", "canonical": question, "ambiguity_status": "unambiguous"},
        "schema": dict(schema),
        "reference": {"code": sql, "result_variable": None},
        "contract": {"output_grain": [], "measures": [], "units": None, "currency_basis": None,
                     "revenue_basis": None, "order_matters": bool(order_matters)},
        "tests": [{"fixture_id": fixture_id, "expected": None, "ground_truth": "gold_execution",
                   "expected_digest": dict(expected_digest) if expected_digest else None}],
        "lineage": {"generator": generator, "generator_version": GENERATOR_VERSION, "seed": None,
                    "template_id": template_family_id, "transformations": list(transformations)},
        "validation": dict(validation),
        "split": None,
        "eval_slices": [],
    }
    rec["keys"] = {k: v for k, v in record_keys(rec).items()
                   if k in {"code_exact", "code_norm", "code_shape", "code_struct", "intent_norm", "intent_template",
                            "prompt_schema"}}
    return rec


def template_family(src: str, code: str) -> str:
    """``<src>.sk_<12 hex>``: SHA-256 of the SQL operation skeleton (``code_struct``: keywords kept,
    identifiers and literals masked), so queries that differ only in table/column names or literal
    values share a template family (used by 1E for ``unseen_template`` hold-outs)."""
    from ..common.normalize import sql_struct

    return f"{src}.sk_{hashlib.sha256(sql_struct(code).encode('utf-8')).hexdigest()[:12]}"


# -------------------------------------------------------------------------------- statistics
def length_stats(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    v = sorted(values)
    q = lambda p: v[min(len(v) - 1, int(round(p * (len(v) - 1))))]  # noqa: E731
    return {"n": len(v), "mean": round(sum(v) / len(v), 2), "min": v[0], "p25": q(0.25), "median": q(0.5),
            "p75": q(0.75), "p90": q(0.9), "max": v[-1]}


# ---------------------------------------------------------------------------------- overlap
def exact_groups(items: Mapping[Hashable, Hashable]) -> list[list[Hashable]]:
    """Groups (size ≥ 2) of ids sharing the same key; members and groups sorted by ``str``."""
    by: dict[Hashable, list[Hashable]] = defaultdict(list)
    for i, k in items.items():
        by[k].append(i)
    return sorted((sorted(g, key=str) for g in by.values() if len(g) > 1), key=lambda g: str(g[0]))


def near_duplicate_groups(texts: Mapping[Hashable, str], threshold: float = 0.9
                          ) -> tuple[list[tuple[Hashable, Hashable, float]], dict[str, list[Hashable]]]:
    """MinHash/LSH near-duplicates over **distinct** texts (DESIGN.md §4): exact text duplicates are
    collapsed to one representative first (``common.minhash`` pairs identical texts with J = 1).

    Returns ``(pairs, members)`` where ``pairs`` are ``(text_a, text_b, jaccard)`` over distinct
    texts (sorted) and ``members`` maps each distinct text to the ids carrying it.
    """
    members: dict[str, list[Hashable]] = defaultdict(list)
    for i, t in texts.items():
        members[t].append(i)
    distinct = sorted(members)
    pairs = minhash.near_duplicate_pairs({i: t for i, t in enumerate(distinct)}, threshold=threshold)
    out = [(distinct[a], distinct[b], j) for a, b, j in pairs]
    return out, dict(members)


def shingle_jaccard(a: str, b: str, k: int = 5) -> float:
    return minhash.jaccard(minhash.shingles(a, k), minhash.shingles(b, k))


def iter_records(path: str | Path, *, share_schemas: bool = True):
    """Stream v2 records from a JSONL file. With ``share_schemas`` identical ``schema`` blocks are
    interned (one Python object per distinct schema), so loading e.g. all FINCH records costs memory
    proportional to the number of databases, not records. Treat the shared schemas as read-only."""
    cache: dict[str, Any] = {}
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            if share_schemas and isinstance(rec.get("schema"), dict):
                key = hashlib.sha256(canonical_json(rec["schema"]).encode("utf-8")).hexdigest()
                rec["schema"] = cache.setdefault(key, rec["schema"])
            yield rec


def counter_dict(c: Counter) -> dict[str, int]:
    return {str(k): v for k, v in sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0])))}


def dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


__all__ += ["counter_dict", "declared_stats", "dumps", "intent_norm", "iter_records", "logical_type",
            "shingle_jaccard", "template_family"]
