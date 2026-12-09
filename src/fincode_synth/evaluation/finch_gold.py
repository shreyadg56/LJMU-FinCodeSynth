"""Execution-based scoring of FINCH text-to-SQL records against locally verified SQLite databases.

FINCH curated records carry no inline expected rows (``tests[0].expected is None``, ``ground_truth =
gold_execution``), so :class:`~fincode_synth.evaluation.v2_harness.Scorer` scores them by exact match only.
This module makes them executable:

1. :func:`build_gold` verifies each needed database (sha256 for LFS files, git blob sha1 otherwise, both
   from ``data/manifests/finch.json``), runs every record's gold SQL read-only through
   :func:`execution.sql_runner.run_sql` and writes ``data/interim/finch/gold_outputs.jsonl.gz``
   (git-ignored: FINCH is CC BY-NC 4.0, ``may_redistribute = false``). Gold status per task:
   ``ok`` (non-empty result), ``empty`` (zero rows), ``error``, ``timeout``, ``truncated`` or
   ``db_missing`` (database absent or not verified). Each ``ok`` gold is also re-run with
   ``PRAGMA reverse_unordered_selects`` to flag ``order_sensitive`` (plan-dependent) results, and each
   ``empty`` gold with ``= '<literal>' COLLATE NOCASE`` to count golds emptied by FINCH's lower-cased
   string literals (diagnostics only; neither changes the status).
2. :class:`FinchGoldScorer` scores a prediction with exactly the keys and semantics of ``Scorer.score``:
   a record is ``executable`` only when its gold status is ``ok``; the prediction runs on the same
   database and is compared with :func:`execution.compare.compare_results` using
   ``rec.get("compare_rules") or {}`` (as ``Scorer``); outcomes use ``v2_harness`` helpers.

CLI (``python -m fincode_synth.evaluation.finch_gold {build,selfcheck,all}``) also writes the committable,
counts-only ``reports/phase2/finch_gold/finch_gold_summary.json`` (no rows, questions or SQL).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sqlite3
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..execution.compare import compare_results, explain_mismatch
from ..execution.results import frame_result
from ..execution.sql_runner import _authorizer, run_sql
from ..ingest.sql_common import classify_sql_error
from .v2_harness import _failure_category, _record_outcome, exact_match, syntax_ok

__all__ = ["GOLD_PATH", "STATUSES", "SUMMARY_PATH", "FinchGoldScorer", "build_gold", "load_gold", "verify_databases"]

GOLD_PATH = Path("data/interim/finch/gold_outputs.jsonl.gz")
DB_INDEX_PATH = Path("data/interim/finch/db_index.json")
MANIFEST_PATH = Path("data/manifests/finch.json")
SUMMARY_PATH = Path("reports/phase2/finch_gold/finch_gold_summary.json")
STATUSES = ("ok", "empty", "error", "timeout", "truncated", "db_missing")
MAX_ROWS = 200_000
MAX_WORKERS = 4


def _sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _file_digest(p: Path, kind: str) -> str:
    if kind == "sha256":
        h = hashlib.sha256()
    else:
        h = hashlib.sha1()
        h.update(f"blob {p.stat().st_size}\0".encode())
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _code_version(root: Path) -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
        except Exception:  # noqa: BLE001 - not a git checkout
            return None

    status = git("status", "--porcelain")
    return {"git_commit": git("rev-parse", "HEAD"), "git_branch": git("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": None if status is None else bool(status)}


# ------------------------------------------------------------------------------------ databases
def verify_databases(root: Path = Path("."), fixture_ids: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
    """``{fixture_id: {path, status, checksum_kind, checksum, bytes}}`` for the databases in
    ``db_index.json``; ``status`` is ``verified``, ``missing``, ``checksum_mismatch`` or ``no_manifest_entry``."""
    root = Path(root)
    index = json.loads((root / DB_INDEX_PATH).read_text(encoding="utf-8"))
    man = json.loads((root / MANIFEST_PATH).read_text(encoding="utf-8"))
    expected = {f["path"]: f for f in man.get("files_not_retrieved", [])}
    wanted = sorted(set(fixture_ids) if fixture_ids is not None else index)
    out: dict[str, dict[str, Any]] = {}
    digests: dict[str, tuple[str, str, str | None, int | None]] = {}
    for fid in wanted:
        rel = index.get(fid)
        if rel is None:
            out[fid] = {"path": None, "status": "no_index_entry", "checksum_kind": None, "checksum": None, "bytes": None}
            continue
        if rel not in digests:
            p, f = root / rel, expected.get(rel)
            kind = "sha256" if f and f.get("sha256_expected") else "git_blob_sha1"
            if f is None:
                digests[rel] = ("no_manifest_entry", kind, None, None)
            elif not p.exists():
                digests[rel] = ("missing", kind, None, None)
            else:
                got = _file_digest(p, kind)
                want = f["sha256_expected"] if kind == "sha256" else f.get("git_blob_sha1_expected")
                digests[rel] = ("verified" if got == want else "checksum_mismatch", kind, got, p.stat().st_size)
        st, kind, got, size = digests[rel]
        out[fid] = {"path": rel, "status": st, "checksum_kind": kind, "checksum": got, "bytes": size}
    return out


# --------------------------------------------------------------------------------- gold build
def _strip(sql: str) -> str:
    text = sql.strip()
    while text.endswith(";"):
        text = text[:-1].rstrip()
    return text


_EQ_LITERAL = re.compile(r"(=\s*'[^']*')")


def _run_reversed(sql: str, db_path: str, timeout_s: float, max_rows: int, *, reverse: bool = True
                  ) -> dict[str, Any] | None:
    """Re-run ``sql`` read-only with ``PRAGMA reverse_unordered_selects`` (same authorizer as ``run_sql``);
    a result that changes reveals dependence on the scan order (e.g. LIMIT without a total ORDER BY)."""
    uri = f"file:{Path(db_path).resolve().as_posix()}?mode=ro&immutable=1"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
    except sqlite3.Error:
        return None
    try:
        if reverse:
            con.execute("PRAGMA reverse_unordered_selects = 1")  # connection-local; nothing is written
        con.set_authorizer(_authorizer)
        deadline = time.monotonic() + timeout_s
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 1000)
        cur = con.execute(_strip(sql))
        rows = cur.fetchmany(max_rows + 1)
        return frame_result([d[0] for d in (cur.description or [])], rows[:max_rows], len(rows) > max_rows)
    except (sqlite3.Error, ValueError):
        return None
    finally:
        con.close()


def _gold_job(job: tuple[str, str, str | None, float, int, bool, dict[str, Any]]) -> dict[str, Any]:
    task_id, sql, db_abs, timeout_s, max_rows, probe, rules = job
    row: dict[str, Any] = {"task_id": task_id, "status": "db_missing", "expected": None, "error_type": None,
                           "error": None, "elapsed_s": None, "n_rows": None, "order_sensitive": None,
                           "empty_nonempty_nocase": None}
    if db_abs is None:
        return row
    run = run_sql(sql, db_abs, timeout_s=timeout_s, max_rows=max_rows)
    row["elapsed_s"] = run.elapsed_s
    if not run.ok:
        cls = classify_sql_error(run.error) or "error"
        row.update(status="timeout" if cls == "timeout" else "error", error_type=f"sql_{cls}",
                   error=(run.error or "")[:500])
        return row
    res = run.result or {}
    row.update(expected=res, n_rows=len(res.get("rows") or []))
    if run.truncated:
        row["status"] = "truncated"
    elif not res.get("rows") or not res.get("columns"):
        row["status"] = "empty"
        if probe and _EQ_LITERAL.search(sql):
            # diagnostic only (status unchanged): FINCH lower-cased string literals but not the databases
            alt = _run_reversed(_EQ_LITERAL.sub(r"\1 COLLATE NOCASE", sql), db_abs, timeout_s, max_rows, reverse=False)
            row["empty_nonempty_nocase"] = None if alt is None else bool(alt.get("rows"))
    else:
        row["status"] = "ok"
        if probe:
            rev = _run_reversed(sql, db_abs, timeout_s, max_rows)
            row["order_sensitive"] = None if rev is None else not compare_results(rev, res, rules)[0]
    return row


def _finch_records(partitions: Sequence[str]) -> list[tuple[str, dict[str, Any]]]:
    from ..curation.load import iter_curated

    return [(p, rec) for p in partitions for rec in iter_curated(partition=p, source="finch")]


def build_gold(root: Path = Path("."), partitions: Sequence[str] = ("validation", "test"), timeout_s: float = 10.0,
               *, processes: int = MAX_WORKERS, max_rows: int = MAX_ROWS, probe_order: bool = True,
               records: Sequence[tuple[str, Mapping[str, Any]]] | None = None,
               out_path: Path | None = None) -> dict[str, Any]:
    """Execute every FINCH record's gold SQL read-only on its verified database and write the gold file
    (one JSON line per task). Returns counts (by partition × status, by partition × db × status, …) plus
    the database verification. ``records`` (``[(partition, record)]``) overrides loading the curated set."""
    root = Path(root)
    t0 = time.monotonic()
    recs = list(records) if records is not None else _finch_records(partitions)
    fids = sorted({rec["tests"][0]["fixture_id"] for _, rec in recs})
    dbs = verify_databases(root, fids)
    jobs, meta = [], {}
    for part, rec in recs:
        fid = rec["tests"][0]["fixture_id"]
        d = dbs[fid]
        db_abs = str((root / d["path"]).resolve()) if d["status"] == "verified" else None
        sql = rec["reference"]["code"]
        meta[rec["task_id"]] = {"partition": part, "fixture_id": fid, "db_path": d["path"],
                                "origin": (rec.get("source") or {}).get("finch_db_name"), "sql_sha256": _sha256_text(sql)}
        jobs.append((rec["task_id"], sql, db_abs, timeout_s, max_rows, probe_order, dict(rec.get("compare_rules") or {})))
    jobs.sort(key=lambda j: (j[2] or "", j[0]))  # group by database for page-cache locality
    n_proc = max(1, min(int(processes), MAX_WORKERS))
    if n_proc == 1 or len(jobs) < 8:
        rows = [_gold_job(j) for j in jobs]
    else:
        with ProcessPoolExecutor(max_workers=n_proc) as ex:
            rows = list(ex.map(_gold_job, jobs, chunksize=4))
        # a timeout under parallel load is retried alone, so the status does not depend on concurrency
        by_id = {j[0]: j for j in jobs}
        rows = [_gold_job(by_id[r["task_id"]]) if r["status"] == "timeout" else r for r in rows]
    rows = sorted(({**meta[r["task_id"]], **r} for r in rows), key=lambda r: r["task_id"])
    out = Path(out_path) if out_path is not None else root / GOLD_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wt", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    return _gold_counts(rows, dbs, time.monotonic() - t0, out)


def _gold_counts(rows: Sequence[Mapping[str, Any]], dbs: Mapping[str, Mapping[str, Any]], elapsed: float,
                 out: Path) -> dict[str, Any]:
    by_part: dict[str, Counter] = defaultdict(Counter)
    by_db: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    by_origin: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    err: dict[str, Counter] = defaultdict(Counter)
    order: dict[str, Counter] = defaultdict(Counter)
    times: dict[str, list[float]] = defaultdict(list)
    all_null = Counter()
    nocase: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        p = r["partition"]
        by_part[p][r["status"]] += 1
        by_db[p][r["fixture_id"].removeprefix("finch:")][r["status"]] += 1
        by_origin[p][r["origin"] or "?"][r["status"]] += 1
        if r["error_type"]:
            err[p][r["error_type"]] += 1
        if r["status"] == "empty":
            nocase[p][{True: "nonempty_with_nocase_literals", False: "still_empty",
                       None: "not_probed"}[r.get("empty_nonempty_nocase")]] += 1
        if r["status"] == "ok":
            order[p][{True: "order_sensitive", False: "stable", None: "probe_failed"}[r["order_sensitive"]]] += 1
            if all(v is None for row in r["expected"]["rows"] for v in row):
                all_null[p] += 1
        if r["elapsed_s"] is not None:
            times[p].append(r["elapsed_s"])

    def cdict(c: Mapping[str, int]) -> dict[str, int]:
        return {k: c[k] for k in sorted(c)}

    def tstats(v: list[float]) -> dict[str, float] | None:
        if not v:
            return None
        v = sorted(v)
        return {"n": len(v), "total_s": round(sum(v), 2), "median_s": round(statistics.median(v), 4),
                "p95_s": round(v[min(len(v) - 1, int(0.95 * len(v)))], 4), "max_s": round(v[-1], 3)}

    used = {r["fixture_id"] for r in rows}
    return {
        "n_records": len(rows),
        "by_partition_status": {p: cdict(c) for p, c in sorted(by_part.items())},
        "by_partition_origin_status": {p: {o: cdict(c) for o, c in sorted(d.items())} for p, d in sorted(by_origin.items())},
        "by_partition_db_status": {p: {db: cdict(c) for db, c in sorted(d.items())} for p, d in sorted(by_db.items())},
        "error_classes": {p: cdict(c) for p, c in sorted(err.items())},
        "ok_order_probe": {p: cdict(c) for p, c in sorted(order.items())},
        "ok_all_null_results": cdict(all_null),
        "ok_all_null_task_ids": sorted(r["task_id"] for r in rows if r["status"] == "ok"
                                       and all(v is None for row in r["expected"]["rows"] for v in row)),
        "empty_case_probe": {p: cdict(c) for p, c in sorted(nocase.items())},
        "order_sensitive_task_ids": sorted(r["task_id"] for r in rows if r["order_sensitive"]),
        "gold_elapsed": {p: tstats(v) for p, v in sorted(times.items())},
        "runtime_s": round(elapsed, 1),
        "databases": {"summary": cdict(Counter(d["status"] for f, d in dbs.items() if f in used)),
                      "files": [{"fixture_id": f, **d} for f, d in sorted(dbs.items()) if f in used]},
        "gold_file": {"path": out.as_posix(), "sha256": _file_digest(out, "sha256")},
    }


def load_gold(root: Path = Path("."), path: Path | None = None) -> dict[str, dict[str, Any]]:
    """``{task_id: gold row}`` from ``data/interim/finch/gold_outputs.jsonl.gz``."""
    p = Path(path) if path is not None else Path(root) / GOLD_PATH
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        return {(r := json.loads(line))["task_id"]: r for line in fh if line.strip()}


# ------------------------------------------------------------------------------------- scoring
class FinchGoldScorer:
    """Score SQL predictions for FINCH records against locally computed gold outputs.

    ``score`` returns exactly the keys of ``v2_harness.Scorer.score``::

        gold = load_gold(Path("."))
        with FinchGoldScorer(gold) as sc:
            row = sc.score(record, predicted_sql)

    A record is executable only when its gold status is ``ok``, the database exists and the gold was built
    from the record's current reference SQL (``sql_sha256``); otherwise it is scored by ``em`` only.
    """

    def __init__(self, gold: Mapping[str, Mapping[str, Any]], timeout_s: float = 5.0, *, root: Path = Path("."),
                 max_rows: int = MAX_ROWS):
        self.gold, self.timeout_s, self.max_rows = gold, timeout_s, max_rows
        self.root = Path(root)
        self._cache: dict[tuple[str, str], dict[str, Any]] = {}
        self.stats: Counter = Counter()

    def __enter__(self) -> "FinchGoldScorer":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._cache.clear()

    def _db(self, g: Mapping[str, Any]) -> Path:
        p = Path(g["db_path"])
        return p if p.is_absolute() else self.root / p

    def executable(self, rec: Mapping[str, Any]) -> bool:
        g = self.gold.get(rec["task_id"])
        if g is None or g.get("status") != "ok" or not g.get("db_path") or not rec.get("tests"):
            return False
        if g.get("sql_sha256") and g["sql_sha256"] != _sha256_text(rec["reference"]["code"]):
            self.stats["stale_gold"] += 1
            return False
        return self._db(g).exists()

    def _run(self, code: str, db: Path) -> dict[str, Any]:
        key = (code, str(db))
        hit = self._cache.get(key)
        if hit is not None:
            self.stats["cache_hits"] += 1
            return hit
        self.stats["executions"] += 1
        run = run_sql(code, db, timeout_s=self.timeout_s, max_rows=self.max_rows)
        err = None if run.ok else f"sql_{classify_sql_error(run.error) or 'error'}"
        res = {"ok": bool(run.ok and not run.truncated), "result": run.result if run.ok else None, "error_type": err,
               "error": None if run.ok else (run.error or "")[:500], "truncated": bool(run.ok and run.truncated)}
        self._cache[key] = res
        return res

    def score(self, rec: Mapping[str, Any], code: str) -> dict[str, Any]:
        """Score one prediction for one record (same keys and semantics as ``Scorer.score``)."""
        return self._score(rec, code)[0]

    def _score(self, rec: Mapping[str, Any], code: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        lang = rec["language"]
        out: dict[str, Any] = {"em": exact_match(code, rec["reference"]["code"], lang),
                               "syntax_ok": syntax_ok(code, lang), "executable": False, "ex": None,
                               "exec_ok": None, "fixtures_matched": None, "n_fixtures": None, "error_types": "",
                               "outcome": None, "fixture_outcomes": ""}
        if not self.executable(rec):
            return out, []
        g = self.gold[rec["task_id"]]
        expected, db = g["expected"], self._db(g)
        rules = rec.get("compare_rules") or {}
        matched = ran = 0
        errors: Counter = Counter()
        details: list[dict[str, Any]] = []
        tests = rec["tests"]
        for t in tests:
            res = self._run(code, db)
            if res["ok"]:
                ran += 1
                ok, _ = compare_results(res["result"], expected, rules)
                matched += int(ok)
                code_, detail = explain_mismatch(res["result"], expected, rules)
                outcome = "pass" if ok else f"mismatch:{code_}"
            elif res.get("truncated"):
                errors["truncated"] += 1
                outcome, detail = "mismatch:truncated", "result exceeded the row limit"
            else:
                errors[res["error_type"]] += 1
                outcome, detail = _failure_category(lang, res["error_type"]), res.get("error") or ""
            details.append({"fixture_id": t["fixture_id"], "outcome": outcome, "detail": detail,
                            "error_type": res["error_type"], "result": res["result"], "expected": expected})
        out.update(executable=True, ex=matched == len(tests), exec_ok=ran == len(tests),
                   fixtures_matched=matched, n_fixtures=len(tests),
                   error_types=";".join(f"{k}:{v}" for k, v in sorted(errors.items())),
                   outcome=_record_outcome([d["outcome"] for d in details]),
                   fixture_outcomes=";".join(f"{d['fixture_id']}={d['outcome']}" for d in details))
        return out, details

    def trace(self, rec: Mapping[str, Any], code: str, *, max_rows: int = 5) -> dict[str, Any]:
        """Evaluation trace of one prediction (same shape as ``Scorer.trace``)."""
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


# ------------------------------------------------------------------------------------ self-check
def _selfcheck_chunk(args: tuple[str, float, list[dict[str, Any]], dict[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    root, timeout_s, recs, gold = args
    sc = FinchGoldScorer(gold, timeout_s=timeout_s, root=Path(root))
    out = []
    for rec in recs:
        s = sc.score(rec, rec["reference"]["code"])
        out.append({"task_id": rec["task_id"], "executable": s["executable"], "ex": s["ex"], "em": s["em"],
                    "outcome": s["outcome"]})
    return out


def self_check(root: Path = Path("."), partitions: Sequence[str] = ("validation", "test"), timeout_s: float = 5.0,
               *, processes: int = MAX_WORKERS, gold: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Score every record's own gold SQL: ``ex`` must be True wherever the gold status is ``ok``."""
    root = Path(root)
    t0 = time.monotonic()
    gold = dict(gold) if gold is not None else load_gold(root)
    recs = _finch_records(partitions)
    part_of = {rec["task_id"]: p for p, rec in recs}
    n_proc = max(1, min(int(processes), MAX_WORKERS))
    chunks = [[rec for _, rec in recs][i::n_proc] for i in range(n_proc)]
    args = [(str(root.resolve()), timeout_s, c, {r["task_id"]: gold[r["task_id"]] for r in c if r["task_id"] in gold})
            for c in chunks if c]
    if len(args) == 1:
        rows = _selfcheck_chunk(args[0])
    else:
        with ProcessPoolExecutor(max_workers=len(args)) as ex:
            rows = [r for chunk in ex.map(_selfcheck_chunk, args) for r in chunk]
    res: dict[str, Any] = {"timeout_s": timeout_s, "by_partition": {}, "failures": []}
    for p in partitions:
        prow = [r for r in rows if part_of[r["task_id"]] == p]
        ex_rows = [r for r in prow if r["executable"]]
        n_pass = sum(bool(r["ex"]) for r in ex_rows)
        res["by_partition"][p] = {"records": len(prow), "executable": len(ex_rows), "ex_true": n_pass,
                                  "pass_rate": round(n_pass / len(ex_rows), 6) if ex_rows else None,
                                  "em_true": sum(bool(r["em"]) for r in prow),
                                  "outcomes": dict(sorted(Counter(r["outcome"] for r in ex_rows).items()))}
    res["failures"] = sorted(({"task_id": r["task_id"], "partition": part_of[r["task_id"]], "outcome": r["outcome"],
                               "gold_elapsed_s": gold[r["task_id"]].get("elapsed_s"),
                               "order_sensitive": gold[r["task_id"]].get("order_sensitive")}
                              for r in rows if r["executable"] and not r["ex"]), key=lambda x: x["task_id"])
    n_ex = sum(v["executable"] for v in res["by_partition"].values())
    n_ok = sum(v["ex_true"] for v in res["by_partition"].values())
    res["overall"] = {"executable": n_ex, "ex_true": n_ok, "pass_rate": round(n_ok / n_ex, 6) if n_ex else None}
    res["runtime_s"] = round(time.monotonic() - t0, 1)
    return res


# ------------------------------------------------------------------------------------------- CLI
def _write_summary(root: Path, update: Mapping[str, Any]) -> Path:
    p = root / SUMMARY_PATH
    cur = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    cur.update(update)
    cur.update({"generated_utc": _utc_now(), "code_version": _code_version(root),
                "module": "fincode_synth.evaluation.finch_gold",
                "licence_note": "FINCH is CC BY-NC 4.0 (may_redistribute=false): this file holds counts, ids and "
                                "hashes only; gold outputs stay in the git-ignored " + GOLD_PATH.as_posix()})
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(dict(sorted(cur.items())), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fincode_synth.evaluation.finch_gold", description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["build", "selfcheck", "all"])
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--partitions", nargs="+", default=["validation", "test"])
    ap.add_argument("--gold-timeout", type=float, default=10.0, help="gold SQL timeout (s)")
    ap.add_argument("--timeout", type=float, default=5.0, help="prediction timeout used by selfcheck (s)")
    ap.add_argument("--processes", type=int, default=MAX_WORKERS, help=f"worker processes (max {MAX_WORKERS})")
    ap.add_argument("--no-order-probe", action="store_true", help="skip the reverse_unordered_selects probe")
    args = ap.parse_args(argv)
    root = args.root
    if args.cmd in ("build", "all"):
        counts = build_gold(root, args.partitions, args.gold_timeout, processes=args.processes,
                            probe_order=not args.no_order_probe)
        counts["gold_file"]["path"] = GOLD_PATH.as_posix()
        p = _write_summary(root, {"gold": counts, "params": {"partitions": args.partitions, "gold_timeout_s": args.gold_timeout,
                                                             "max_rows": MAX_ROWS, "processes": args.processes,
                                                             "order_probe": not args.no_order_probe}})
        print(json.dumps({"by_partition_status": counts["by_partition_status"], "databases": counts["databases"]["summary"],
                          "runtime_s": counts["runtime_s"]}, indent=1), file=sys.stderr)
        print(f"wrote {GOLD_PATH} and {p}", file=sys.stderr)
    if args.cmd in ("selfcheck", "all"):
        res = self_check(root, args.partitions, args.timeout, processes=args.processes)
        key = "self_check" if args.timeout == 5.0 else f"self_check_timeout_{args.timeout:g}s"
        p = _write_summary(root, {key: res})
        print(json.dumps({"overall": res["overall"], "failures": len(res["failures"])}, indent=1), file=sys.stderr)
        print(f"updated {p}", file=sys.stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
