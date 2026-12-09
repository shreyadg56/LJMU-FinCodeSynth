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
* ``em`` (exact match) – ``common.normalize.code_norm`` of prediction and reference are equal.

Only records whose tests carry expected outputs are executable: the internal slices (synthetic v2 and the
paired UCI/SEC benchmark). FINCH/Spider gold SQL has no database here and DS-1000 must be scored with its
official harness, so those records get ``em`` only. Identical ``(language, code, fixture)`` jobs run once.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

from ..common.normalize import code_norm
from ..curation.config import Config, load_config
from ..curation.inputs import INTERNAL_SOURCES, source_path
from ..curation.load import _source_id
from ..execution.compare import compare_results
from ..execution.py_runner import PythonSandbox
from ..execution.sql_runner import run_sql
from ..ingest.sql_common import classify_sql_error

__all__ = ["Scorer", "exact_match"]


def exact_match(code: str, reference: str, language: str) -> bool:
    """Normalised exact match (DESIGN.md §4 ``code_norm``); unparseable code never matches."""
    try:
        return code_norm(code, language) == code_norm(reference, language)
    except Exception:  # noqa: BLE001 - malformed predictions are simply wrong
        return False


class Scorer:
    """Score predictions against curated records; reuse one sandbox and an execution cache.

    Use as a context manager so the Python worker is always closed::

        with Scorer() as sc:
            row = sc.score(record, predicted_code)
    """

    def __init__(self, cfg: Config | None = None, *, sql_timeout_s: float = 5.0, py_timeout_s: float = 20.0):
        self.cfg = cfg or load_config()
        self.sql_timeout_s, self.py_timeout_s = sql_timeout_s, py_timeout_s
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
        root = self._roots.get(_source_id(dict(rec)))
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
        res = {"ok": bool(run.ok and not run.truncated), "result": run.result if run.ok else None, "error_type": err}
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
        lang = rec["language"]
        out: dict[str, Any] = {"em": exact_match(code, rec["reference"]["code"], lang), "executable": False,
                               "ex": None, "exec_ok": None, "fixtures_matched": None, "n_fixtures": None,
                               "error_types": ""}
        if not self.executable(rec):
            return out
        names = [t["name"] for t in (rec.get("schema") or {}).get("tables") or []]
        rules = rec.get("compare_rules") or {}
        matched = ran = 0
        errors: Counter = Counter()
        tests = rec["tests"]
        for t in tests:
            fdir = self._fixture_dir(rec, t["fixture_id"])
            assert fdir is not None
            res = self._run(lang, code, fdir, names)
            if res["ok"]:
                ran += 1
                ok, _ = compare_results(res["result"], t["expected"], rules)
                matched += int(ok)
            else:
                errors[res["error_type"]] += 1
        out.update(executable=True, ex=matched == len(tests), exec_ok=ran == len(tests),
                   fixtures_matched=matched, n_fixtures=len(tests),
                   error_types=";".join(f"{k}:{v}" for k, v in sorted(errors.items())))
        return out
