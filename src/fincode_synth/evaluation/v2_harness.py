"""Execution-based scoring of code predictions on curated FinCodeSynth v2.0 records (Phase 2 harness).

A prediction is scored exactly as the references were validated in 1C/1D/1E (DESIGN.md §5):

* **SQL** runs read-only on each test fixture's ``fixture.sqlite`` (:func:`execution.sql_runner.run_sql`);
* **Pandas** runs in the isolated sandbox (:class:`execution.py_runner.PythonSandbox`) with the record's
  schema tables bound as DataFrames loaded from the fixture CSVs (logical types from ``fixture.json``);
* each output is compared with the record's stored independent-oracle expected result using the record's
  ``compare_rules`` (:func:`execution.compare.compare_results`: column names ignored, order significant,
  row order ignored unless ``order_matters``, numeric tolerance, NULL = NULL).

Metrics per record:

* ``ex`` (execution accuracy) – the prediction matches the expected output on **every** test fixture;
* ``exec_ok`` – it runs without error (and untruncated) on every fixture;
* ``fixtures_matched`` / ``n_fixtures`` – partial credit, reported separately, never mixed into ``ex``;
* ``error_types`` – failure causes per fixture run: Python exception names, or ``sql_<class>`` for SQL
  (``ingest.sql_common.classify_sql_error``: ``no_such_table``, ``no_such_column``, ``syntax_error``, …);
* ``em`` (exact match) – ``common.normalize.code_norm`` of prediction and reference are equal;
* ``syntax_ok`` (syntax validity) – Python parses (``ast``); SQL compiles in SQLite up to name resolution
  (``EXPLAIN`` on an empty database: unknown tables are not syntax errors);
* ``outcome`` – one end-to-end category per record, kept in every denominator (Phase 1B protocol §5):
  ``pass`` (all fixtures match), else the first of ``syntax_error``, ``policy_rejection``, ``timeout``,
  ``runtime_error`` or ``mismatch:<code>`` (``execution.compare.MISMATCH_CODES``: ``column_count``,
  ``row_count``, ``null_mismatch``, ``value_mismatch``, ``row_order``, ``truncated``) over its fixtures;
  ``fixture_outcomes`` lists ``fixture_id=outcome`` for every fixture.

Only records whose tests carry expected outputs are executable: the internal slices (synthetic v2 and the
paired UCI/SEC benchmark). FINCH/Spider gold SQL has no database here and DS-1000 must be scored with its
official harness, so those records get ``em`` only. Identical ``(language, code, fixture)`` jobs run once.
"""
from __future__ import annotations

import ast
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

from ..common.normalize import code_norm
from ..curation.config import Config, load_config
from ..curation.inputs import INTERNAL_SOURCES, source_path
from ..curation.load import _source_id
from ..execution.compare import compare_results, explain_mismatch
from ..execution.py_runner import PythonSandbox
from ..execution.sql_runner import run_sql
from ..ingest.sql_common import classify_sql_error

__all__ = ["OUTCOME_ORDER", "Scorer", "exact_match", "syntax_ok"]

# precedence when a record's fixtures fail differently (the first listed wins)
OUTCOME_ORDER = ("syntax_error", "policy_rejection", "timeout", "runtime_error", "mismatch", "pass")
_SQL_SYNTAX = {"syntax_error"}
_SQL_POLICY = {"not_authorized", "multi_statement"}
_PY_SYNTAX = {"SyntaxError"}
_PY_POLICY = {"PolicyViolation"}
_PY_TIMEOUT = {"Timeout"}


def exact_match(code: str, reference: str, language: str) -> bool:
    """Normalised exact match (DESIGN.md §4 ``code_norm``); unparseable code never matches."""
    try:
        return code_norm(code, language) == code_norm(reference, language)
    except Exception:  # noqa: BLE001 - malformed predictions are simply wrong
        return False


def syntax_ok(code: str, language: str) -> bool:
    """Syntax validity independent of any database: Python ``ast.parse``; SQL ``EXPLAIN`` on an empty
    in-memory SQLite database, where only grammar errors count (unknown tables/columns do not)."""
    if language == "python":
        try:
            ast.parse(code)
            return True
        except (SyntaxError, ValueError):
            return False
    con = sqlite3.connect(":memory:")
    try:
        con.execute("EXPLAIN " + code.strip().rstrip(";"))
        return True
    except sqlite3.Error as exc:
        return classify_sql_error(str(exc)) not in {"syntax_error", "multi_statement"}
    finally:
        con.close()


def _failure_category(language: str, error_type: str | None) -> str:
    if language == "sql":
        cls = (error_type or "").removeprefix("sql_")
        if cls in _SQL_SYNTAX:
            return "syntax_error"
        if cls in _SQL_POLICY:
            return "policy_rejection"
        if cls == "timeout":
            return "timeout"
        return "runtime_error"
    if error_type in _PY_SYNTAX:
        return "syntax_error"
    if error_type in _PY_POLICY:
        return "policy_rejection"
    if error_type in _PY_TIMEOUT:
        return "timeout"
    return "runtime_error"


def _record_outcome(fixture_outcomes: list[str]) -> str:
    for cat in OUTCOME_ORDER:
        for o in fixture_outcomes:
            if o == cat or o.startswith(cat + ":"):
                return o
    return "pass"


class Scorer:
    """Score predictions against curated records; reuse one sandbox and an execution cache.

    Use as a context manager so the Python worker is always closed::

        with Scorer() as sc:
            row = sc.score(record, predicted_code)
    """

    def __init__(self, cfg: Config | None = None, *, sql_timeout_s: float = 5.0, py_timeout_s: float = 20.0,
                 fixture_root: Path | None = None):
        """``fixture_root`` resolves every record's fixtures under one directory (e.g. the Phase 1B pilot);
        by default fixtures come from the curated inputs' ``fixtures/`` directories."""
        self.cfg = cfg or load_config()
        self.sql_timeout_s, self.py_timeout_s = sql_timeout_s, py_timeout_s
        self.fixture_root = Path(fixture_root) if fixture_root is not None else None
        self._roots = {s: p.parent / "fixtures" for s in INTERNAL_SOURCES for p in source_path(self.cfg, s)[:1]}
        self._meta: dict[Path, dict[str, Any] | None] = {}
        self._cache: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self._sandbox: PythonSandbox | None = None
        self.stats: Counter = Counter()

    # ------------------------------------------------------------------------------- lifecycle
    def __enter__(self) -> "Scorer":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._sandbox is not None:
            self._sandbox.close()
            self._sandbox = None

    # --------------------------------------------------------------------------------- helpers
    def _fixture_dir(self, rec: Mapping[str, Any], fixture_id: str) -> Path | None:
        root = self.fixture_root or self._roots.get(_source_id(dict(rec)))
        return root / fixture_id if root is not None else None

    def _tables(self, fdir: Path) -> dict[str, Any] | None:
        if fdir not in self._meta:
            p = fdir / "fixture.json"
            self._meta[fdir] = json.loads(p.read_text(encoding="utf-8"))["tables"] if p.exists() else None
        return self._meta[fdir]

    def _run(self, language: str, code: str, fdir: Path, names: list[str]) -> dict[str, Any]:
        key = (language, code, str(fdir), ",".join(names))
        hit = self._cache.get(key)
        if hit is not None:
            self.stats["cache_hits"] += 1
            return hit
        self.stats["executions"] += 1
        if language == "sql":
            run = run_sql(code, fdir / "fixture.sqlite", timeout_s=self.sql_timeout_s)
        else:
            if self._sandbox is None:
                self._sandbox = PythonSandbox()
                self._sandbox.start()
            tables = self._tables(fdir) or {}
            spec = {nm: {"file": f"{nm}.csv", "types": {c["name"]: c["type"] for c in tables[nm]["columns"]}}
                    for nm in names if nm in tables}
            run = self._sandbox.run(code, fixture_dir=fdir, tables=spec, timeout_s=self.py_timeout_s)
        if run.ok:
            err = None
        elif language == "sql":  # SQLite reports every failure as OperationalError; keep the cause
            err = f"sql_{classify_sql_error(run.error) or 'error'}"
        else:
            err = run.error_type or "Error"
        res = {"ok": bool(run.ok and not run.truncated), "result": run.result if run.ok else None, "error_type": err,
               "error": None if run.ok else (run.error or "")[:500], "truncated": bool(run.ok and run.truncated)}
        self._cache[key] = res
        return res

    # ----------------------------------------------------------------------------------- score
    def executable(self, rec: Mapping[str, Any]) -> bool:
        tests = rec.get("tests") or []
        return bool(tests) and all(t.get("expected") is not None for t in tests) \
            and all((d := self._fixture_dir(rec, t["fixture_id"])) is not None and (d / "fixture.json").exists()
                    for t in tests)

    def score(self, rec: Mapping[str, Any], code: str) -> dict[str, Any]:
        """Score one prediction for one record (see module docstring for the metrics)."""
        return self._score(rec, code)[0]

    def _score(self, rec: Mapping[str, Any], code: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        lang = rec["language"]
        out: dict[str, Any] = {"em": exact_match(code, rec["reference"]["code"], lang),
                               "syntax_ok": syntax_ok(code, lang), "executable": False, "ex": None,
                               "exec_ok": None, "fixtures_matched": None, "n_fixtures": None, "error_types": "",
                               "outcome": None, "fixture_outcomes": ""}
        if not self.executable(rec):
            return out, []
        names = [t["name"] for t in (rec.get("schema") or {}).get("tables") or []]
        rules = rec.get("compare_rules") or {}
        matched = ran = 0
        errors: Counter = Counter()
        details: list[dict[str, Any]] = []
        tests = rec["tests"]
        for t in tests:
            fdir = self._fixture_dir(rec, t["fixture_id"])
            assert fdir is not None
            res = self._run(lang, code, fdir, names)
            if res["ok"]:
                ran += 1
                ok, _ = compare_results(res["result"], t["expected"], rules)
                matched += int(ok)
                code_, detail = explain_mismatch(res["result"], t["expected"], rules)
                outcome = "pass" if ok else f"mismatch:{code_}"
            elif res.get("truncated"):
                errors["truncated"] += 1
                outcome, detail = "mismatch:truncated", "result exceeded the row limit"
            else:
                errors[res["error_type"]] += 1
                outcome, detail = _failure_category(lang, res["error_type"]), res.get("error") or ""
            details.append({"fixture_id": t["fixture_id"], "outcome": outcome, "detail": detail,
                            "error_type": res["error_type"], "result": res["result"], "expected": t["expected"]})
        out.update(executable=True, ex=matched == len(tests), exec_ok=ran == len(tests),
                   fixtures_matched=matched, n_fixtures=len(tests),
                   error_types=";".join(f"{k}:{v}" for k, v in sorted(errors.items())),
                   outcome=_record_outcome([d["outcome"] for d in details]),
                   fixture_outcomes=";".join(f"{d['fixture_id']}={d['outcome']}" for d in details))
        return out, details

    def trace(self, rec: Mapping[str, Any], code: str, *, max_rows: int = 5) -> dict[str, Any]:
        """Evaluation trace of one prediction: what the model saw, the program, and per fixture the
        execution outcome with the first rows of the predicted and expected results."""
        from ..common.records import model_input

        summary, details = self._score(rec, code)
        mi = model_input(rec)

        def head(res: Mapping[str, Any] | None) -> dict[str, Any] | None:
            if not res:
                return None
            rows = res.get("rows") or []
            return {"columns": res.get("columns"), "rows": rows[:max_rows], "total_rows": len(rows)}

        return {"task_id": rec["task_id"], "language": rec["language"], "request": mi["intent"],
                "schema_tables": [t["name"] for t in mi["schema"].get("tables") or []],
                "business_rules": sorted(((mi["schema"].get("business_context") or {}).get("definitions") or {})),
                "program": code, "summary": summary,
                "fixtures": [{**{k: d[k] for k in ("fixture_id", "outcome", "detail", "error_type")},
                              "predicted": head(d["result"]), "expected": head(d["expected"])} for d in details]}
