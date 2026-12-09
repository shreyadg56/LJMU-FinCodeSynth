"""Repairs of flagged v1 records and their verification (Phase 1B §3).

A repair is applied only when the intended rule is unambiguous **and** the repaired record passes
every check listed below; otherwise the curation quarantines the record. Repairs never touch
identifiers, string literals or currency codes: a metadata repair copies the fixture header
verbatim and a grain repair only deletes grouping keys from the reference.

``REPAIR_SCHEMA_METADATA`` (DEV-META-01)
    the empty column list of a table in ``schema_context`` is filled with the header of
    ``data/raw/csv/<table>.csv``. Checks: the header equals the SQLite table's columns
    (``dataset_audit.profile_fixture``) and the column list other v1 records declare for the same
    table; every column the code names is declared; no empty column list remains; the reference
    executes in the sandbox and its result covers exactly the declared columns.

``REPAIR_OUTPUT_GRAIN`` (FIN-04)
    the grouping keys the intent does not request are removed from the single ``groupby`` call
    (Python; v1 has no SQL FIN-04 record). Checks: the repaired reference executes in the sandbox;
    FIN-04 no longer fires and every other record rule gives the same verdict; the result equals
    the original result re-aggregated to the requested keys (so only the grain changed); and, when
    the documented SQL counterpart with the same parameters exists (``CROSS_LANGUAGE_PAIRS``), the
    result equals the SQL result rounded to 2 dp.

Variants executed only as evidence (never applied): the net-revenue margin basis for FIN-02
(``gross_sales`` → ``net_sales``) and ``currency`` added to the SQL grouping for FIN-01.
"""
from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from fincode_synth.audit import dataset_audit as A
from fincode_synth.audit import financial_rules as FR
from fincode_synth.audit.code_facts import facts
from fincode_synth.execution.compare import CompareRules, compare_results
from fincode_synth.execution.py_runner import PythonSandbox
from fincode_synth.execution.sql_runner import run_sql

from .audit_bundle import AuditBundle

__all__ = [
    "Executor",
    "Repair",
    "currency_grouping_variant",
    "drop_grouping_keys",
    "net_basis_variant",
    "reaggregate",
    "repair_output_grain",
    "repair_schema_metadata",
]

DB_REL = "data/raw/finance_fixture.db"


@dataclass
class Repair:
    """One repair (applied or proposed) with its verification checks."""

    reason_code: str
    field: str
    before: Any
    after: Any
    checks: dict[str, Any] = field(default_factory=dict)
    note: str = ""

    @property
    def verified(self) -> bool:
        return bool(self.checks) and all(v is True for k, v in self.checks.items() if k.startswith("check_"))

    def as_dict(self) -> dict[str, Any]:
        return {"reason_code": self.reason_code, "field": self.field, "verified": self.verified,
                "checks": dict(sorted(self.checks.items())), "note": self.note}


class Executor:
    """Executes references on the v1 fixture: SQL with ``run_sql`` on ``finance_fixture.db``
    (read-only, immutable URI); Python in one ``PythonSandbox`` (mode ``v1_files``) whose fixture
    directory is a copy of ``data/raw/csv`` made by ``dataset_audit._copy_fixture`` – exactly as
    the Phase 1A audit executes references."""

    def __init__(self, root: str | Path, workdir: str | Path, *, py_timeout: float = 60.0, sql_timeout: float = 10.0):
        self.root = Path(root).resolve()
        self.db = self.root / DB_REL
        self.fixture = Path(workdir) / "verify_fixture"
        A._copy_fixture(self.root, self.fixture)
        self.sb = PythonSandbox()
        self.sb.start()
        self.py_timeout, self.sql_timeout = py_timeout, sql_timeout
        self._cache: dict[str, dict[str, Any]] = {}

    def run(self, language: str, code: str) -> dict[str, Any]:
        """``{"ok", "error_type", "error", "result"}`` (cached per language + code)."""
        key = f"{language}\x1f{code}"
        if key not in self._cache:
            if language == "sql":
                r = run_sql(code, self.db, timeout_s=self.sql_timeout)
            else:
                r = self.sb.run(code, mode="v1_files", fixture_dir=self.fixture, timeout_s=self.py_timeout)
            ok = bool(r.ok) and not r.truncated
            self._cache[key] = {"ok": ok, "error_type": r.error_type, "error": (r.error or "")[:300] or None,
                                "result": r.result if ok else None}
        return self._cache[key]

    def close(self) -> None:
        self.sb.close()

    def __enter__(self) -> "Executor":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# ============================================================ helpers on code and results
def _rule_verdicts(rec: Mapping[str, Any]) -> dict[str, str | None]:
    f = facts(rec["code"], rec["language"])
    return {rid: fn(rec, f) for rid, _, fn in FR.RECORD_RULES}


def _used_columns(code: str, language: str) -> set[str]:
    f = facts(code, language)
    return (set(f.referenced_columns) | set(f.group_keys)) - set(f.created_columns) - set(f.tables)


def _py_literal(keys: Sequence[str]) -> str:
    """Source text of a grouping key argument in the v1 style: ``"a"`` or ``["a", "b"]``."""
    return json.dumps(keys[0]) if len(keys) == 1 else "[" + ", ".join(json.dumps(k) for k in keys) + "]"


def drop_grouping_keys(code: str, language: str, extra: Sequence[str]) -> str | None:
    """Delete the grouping keys ``extra`` from the reference; ``None`` when no unambiguous edit
    exists (SQL, not exactly one ``groupby`` with literal keys, or no key would remain).

    Only the source span of the ``groupby`` key argument is replaced, so every other byte of the
    reference – identifiers, literals, formatting – is unchanged."""
    if language != "python":
        return None
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "groupby" and n.args]
    if len(calls) != 1:
        return None
    arg = calls[0].args[0]
    if not isinstance(arg, (ast.List, ast.Tuple)) or not all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in arg.elts):
        return None
    keys = [e.value for e in arg.elts]
    kept = [k for k in keys if k not in set(extra)]
    if not kept or len(kept) == len(keys) or arg.lineno != arg.end_lineno:
        return None
    lines = code.split("\n")
    line = lines[arg.lineno - 1].encode("utf-8")
    new_line = line[:arg.col_offset] + _py_literal(kept).encode("utf-8") + line[arg.end_col_offset:]
    lines[arg.lineno - 1] = new_line.decode("utf-8")
    return "\n".join(lines)


def reaggregate(result: Mapping[str, Any], keep_positions: Sequence[int], value_position: int) -> dict[str, Any]:
    """Sum column ``value_position`` of a frame result over the columns ``keep_positions``
    (insertion order of the first occurrence)."""
    sums: dict[tuple, float] = {}
    for row in result["rows"]:
        k = tuple(row[i] for i in keep_positions)
        sums[k] = sums.get(k, 0.0) + (row[value_position] or 0.0)
    cols = [result["columns"][i] for i in keep_positions] + [result["columns"][value_position]]
    return {"kind": "frame", "columns": cols, "rows": [list(k) + [v] for k, v in sums.items()], "truncated": False}


def net_basis_variant(code: str) -> str:
    """FIN-02 evidence: the same reference on the net-revenue basis (``gross_sales`` →
    ``net_sales``; result column names are unchanged)."""
    return code.replace("gross_sales", "net_sales")


_SQL_SELECT_FIRST = re.compile(r"^SELECT (\w+),", re.S)
_SQL_GROUP_ONE = re.compile(r"\bGROUP BY (\w+)\b")


def currency_grouping_variant(code: str) -> str | None:
    """FIN-01 evidence: a single-key SQL aggregate with ``currency`` added to SELECT and
    GROUP BY (shows that the 'fix' changes the requested output grain)."""
    if " JOIN " in code or not _SQL_SELECT_FIRST.search(code) or len(_SQL_GROUP_ONE.findall(code)) != 1:
        return None
    code = _SQL_SELECT_FIRST.sub(r"SELECT \1, currency,", code, count=1)
    return _SQL_GROUP_ONE.sub(r"GROUP BY \1, currency", code, count=1)


# ===================================================================== metadata repair
def declared_columns_by_table(records: Sequence[Mapping[str, Any]]) -> dict[str, set[tuple[str, ...]]]:
    """Every non-empty column list declared for each table anywhere in the corpus."""
    out: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for r in records:
        for t in (r.get("schema_context") or {}).get("tables", []):
            if t.get("columns"):
                out[t["name"]].add(tuple(t["columns"]))
    return out


def _result_covers(result: Mapping[str, Any] | None, columns: Sequence[str]) -> bool:
    """The result's columns equal ``columns`` (a transformed table) or one result column holds
    exactly the set ``columns`` (a per-column profile)."""
    if not result:
        return False
    if list(result["columns"]) == list(columns):
        return True
    for j in range(len(result["columns"])):
        vals = [row[j] for row in result["rows"]]
        if len(vals) == len(columns) and set(vals) == set(columns):
            return True
    return False


def repair_schema_metadata(rec: Mapping[str, Any], b: AuditBundle, ex: Executor,
                           declared: Mapping[str, set[tuple[str, ...]]]) -> Repair:
    """Fill every empty column list of ``rec['schema_context']`` from the fixture CSV header."""
    before = rec["schema_context"]
    after = json.loads(json.dumps(before))
    filled: dict[str, list[str]] = {}
    checks: dict[str, Any] = {}
    for t in after.get("tables", []):
        if t.get("columns"):
            continue
        name = t["name"]
        if name not in b.tables:
            checks["check_table_in_fixture"] = False
            continue
        header = [str(c) for c in b.tables[name].columns]
        t["columns"] = header
        filled[name] = header
        prof = b.profile["tables"][name]
        checks["check_header_equals_sqlite_columns"] = (
            prof["sqlite_columns"] == len(header) and all(v["declared_type"] is not None for v in prof["columns"].values()))
        others = declared.get(name, set())
        checks["declared_elsewhere_in_v1"] = sorted(len(o) for o in others)
        checks["check_header_equals_other_v1_declarations"] = all(list(o) == header for o in others)
    new_rec = dict(rec, schema_context=after)
    declared_cols = {c for t in after.get("tables", []) for c in t.get("columns") or []}
    checks["check_code_columns_declared"] = _used_columns(rec["code"], rec["language"]) <= declared_cols
    checks["check_no_empty_column_list"] = all(t.get("columns") for t in after.get("tables", []))
    run = ex.run(rec["language"], rec["code"])
    checks["check_executes"] = run["ok"]
    checks["check_result_covers_declared_columns"] = all(_result_covers(run["result"], cols) for cols in filled.values())
    checks["columns_filled"] = {k: len(v) for k, v in sorted(filled.items())}
    checks["check_other_findings_unchanged"] = _rule_verdicts(new_rec) == _rule_verdicts(rec)
    return Repair("REPAIR_SCHEMA_METADATA", "schema_context", before, after, checks,
                  note="filled from data/raw/csv/<table>.csv header: " + ", ".join(sorted(filled)))


# ======================================================================== grain repair
def _xlang_counterpart(rec: Mapping[str, Any], b: AuditBundle) -> dict[str, Any] | None:
    """The documented SQL counterpart (same pair, equal instance parameters) of a Python record,
    if one exists in v1: ``{"id", "result"}`` for the lowest such id."""
    c = b.corpus
    tmpl = c.template[rec["id"]]
    p = A.task_params(rec)
    for spec in A.CROSS_LANGUAGE_PAIRS:
        if not spec["instance"] or spec[rec["language"]] != tmpl:
            continue
        other = "sql" if rec["language"] == "python" else "python"
        for i in c.ids(other):
            if c.template[i] != spec[other]:
                continue
            q = A.task_params(c.by_id[i])
            if other == "sql" and not all(q.get(k) in allowed for k, allowed in spec["sql_where"].items()):
                continue
            if all(q.get(k) == p.get(k) for k in spec["instance"]):
                return {"id": i, "pair": spec["pair"], "result": b.result(c.by_id[i]).get("_result")}
    return None


def repair_output_grain(rec: Mapping[str, Any], b: AuditBundle, ex: Executor) -> Repair:
    """Drop the grouping keys FIN-04 reports as not requested and verify the result."""
    extra = [k for k in (FR.fin04_output_grain_mismatch(rec, facts(rec["code"], rec["language"])) or "").split(",") if k]
    new_code = drop_grouping_keys(rec["code"], rec["language"], extra)
    checks: dict[str, Any] = {"dropped_keys": extra}
    if new_code is None:
        checks["check_unambiguous_edit"] = False
        return Repair("REPAIR_OUTPUT_GRAIN", "code", rec["code"], None, checks,
                      note="no single literal groupby whose extra keys can be deleted")
    checks["check_unambiguous_edit"] = True
    new_rec = dict(rec, code=new_code)
    before_v, after_v = _rule_verdicts(rec), _rule_verdicts(new_rec)
    checks["check_rule_cleared"] = after_v["FIN-04"] is None
    checks["check_other_findings_unchanged"] = all(before_v[k] == after_v[k] for k in before_v if k != "FIN-04")
    orig = b.result(rec).get("_result")
    run = ex.run(rec["language"], new_code)
    checks["check_executes"] = run["ok"]
    if run["ok"] and orig:
        cols = list(orig["columns"])
        kept = [k for k in facts(rec["code"], rec["language"]).group_keys if k not in extra]
        aggs = facts(rec["code"], rec["language"]).aggregates
        if len(aggs) == 1 and aggs[0][0] == "sum" and all(k in cols for k in kept) and aggs[0][1] in cols:
            expected = reaggregate(orig, [cols.index(k) for k in kept], cols.index(aggs[0][1]))
            same, why = compare_results(run["result"], expected)
            checks["check_equals_original_reaggregated"] = same
            checks["rows_before_after"] = [len(orig["rows"]), len(run["result"]["rows"])]
            total = lambda res, j: round(sum(r[j] or 0.0 for r in res["rows"]), 2)  # noqa: E731
            checks["measure_total_before_after"] = [total(orig, cols.index(aggs[0][1])),
                                                    total(run["result"], len(run["result"]["columns"]) - 1)]
        else:
            checks["check_equals_original_reaggregated"] = False
    cp = _xlang_counterpart(rec, b)
    if cp is not None and run["ok"]:
        same, why = compare_results(run["result"], cp["result"], CompareRules(round_dp=2))
        checks["xlang_counterpart"] = f"{cp['pair']}:{cp['id']}"
        checks["check_equals_sql_counterpart_2dp"] = same
    return Repair("REPAIR_OUTPUT_GRAIN", "code", rec["code"], new_code, checks,
                  note=f"removed unrequested grouping key(s) {', '.join(extra)} from groupby")


# ================================================================ evidence-only variants
def margin_basis_evidence(rec: Mapping[str, Any], b: AuditBundle, ex: Executor) -> Repair:
    """FIN-02: execute the net-revenue-basis variant and measure how far the ratios move."""
    new_code = net_basis_variant(rec["code"])
    new_rec = dict(rec, code=new_code)
    checks: dict[str, Any] = {"check_rule_cleared": FR.fin02_gross_margin_basis(new_rec, facts(new_code, rec["language"])) is None}
    orig = b.result(rec).get("_result")
    run = ex.run(rec["language"], new_code)
    checks["check_executes"] = run["ok"]
    if run["ok"] and orig:
        j0 = list(orig["columns"]).index("gross_margin_ratio")
        j1 = list(run["result"]["columns"]).index("gross_margin_ratio")
        g = {r[0]: r[j0] for r in orig["rows"]}
        n = {r[0]: r[j1] for r in run["result"]["rows"]}
        diffs = [abs(n[k] - g[k]) * 100 for k in g if k in n and g[k] is not None and n[k] is not None]
        checks["groups"] = len(g)
        checks["groups_changed"] = sum(1 for d in diffs if d >= 0.005)
        checks["max_abs_diff_pp"] = round(max(diffs), 2) if diffs else None
        checks["gross_vs_net_pct_by_group"] = {str(k): [round(100 * g[k], 2), round(100 * n[k], 2)]
                                                for k in sorted(g, key=str) if k in n and g[k] is not None and n[k] is not None}
    return Repair("QUARANTINE_GROSS_MARGIN", "code", rec["code"], new_code, checks,
                  note="evidence only: net-revenue basis (gross_sales -> net_sales); not applied because the intent "
                       "does not state the margin basis")
