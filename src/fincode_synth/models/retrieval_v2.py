"""TF-IDF nearest-neighbour retrieval baseline on curated FinCodeSynth v2.0 – the first Phase 2 experiment.

The v1 baseline (:mod:`fincode_synth.models.baseline_retrieval`) returns the code of the most similar
training record. On the v1 split it looked strong because 923 of 1,200 v1 test records have an exact
reference in training (Phase 1A). This module re-runs the same idea on the leakage-checked v2.0 release:

* **Retrieval text = model input only** (``common.records.model_input``). The v1 baseline also used
  ``task_type``, a label that is not part of the model input; it is not used here. Two views:
  ``intent`` (the request text) and ``intent_schema`` (request text + table and column names of the
  schema the model is given).
* **Retrieval corpora = training pools only** (never validation or test), one language at a time:
  ``general`` (``general_<lang>.train``: Spider / CoNaLa + MBPP), ``finance`` (``finance_<lang>.train``:
  FINCH + synthetic v2 SQL / synthetic v2 Pandas) and ``all`` (both). This is the retrieval analogue of
  the RQ1 contrast between domain-agnostic and finance-specific training data.
* **Vectoriser** as in v1: word uni- and bi-grams, ``TfidfVectorizer(ngram_range=(1, 2), min_df=1)``,
  L2-normalised, so the dot product is the cosine similarity. Ties go to the training record with the
  smallest ``task_id`` (training records are sorted), so the run is deterministic.
* **Scoring** on every test record with :class:`fincode_synth.evaluation.v2_harness.Scorer`: execution
  accuracy on the internal slices (synthetic v2, paired UCI/SEC) and normalised exact match everywhere.

``python -m fincode_synth.models.retrieval_v2 --out reports/phase2/retrieval_baseline`` writes
``results.csv.gz`` (one row per configuration × test record; ids and metrics only – retrieved code is not
stored, because FINCH training code may not be redistributed), ``summary.json`` and
``Retrieval_Baseline_Report.md``.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import math
import random
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..common.env import environment
from ..common.io import read_json, write_json, write_text
from ..common.records import model_input
from ..curation.config import load_config
from ..curation.load import _source_id, iter_curated, load_manifest
from ..evaluation.v2_harness import Scorer

__all__ = ["POOLS", "VIEWS", "TfidfRetriever", "model_text", "run_experiment", "summarise", "wilson"]

POOLS: dict[str, tuple[str, ...]] = {"general": ("general",), "finance": ("finance",), "all": ("general", "finance")}
VIEWS = ("intent", "intent_schema")
SLICE_ORDER = ("in_distribution", "unseen_template", "unseen_schema", "paired_real_world", "external",
               "paraphrase", "financial_edge_case")


def model_text(rec: Mapping[str, Any], view: str) -> str:
    """The retrieval text of a record, built from its model input only."""
    mi = model_input(rec)
    if view == "intent":
        return mi["intent"]
    if view != "intent_schema":
        raise ValueError(f"unknown view {view!r}")
    names: list[str] = []
    for t in mi["schema"].get("tables") or []:
        names.append(t.get("name", ""))
        names.extend(c.get("name", "") for c in t.get("columns") or [])
    return mi["intent"] + "\n" + " ".join(n for n in names if n)


class TfidfRetriever:
    """Nearest neighbour by TF-IDF cosine similarity over a fixed training corpus."""

    def __init__(self, view: str = "intent", ngram_range: tuple[int, int] = (1, 2)):
        self.view, self.ngram_range = view, ngram_range
        self.records: list[Mapping[str, Any]] = []

    def fit(self, records: Sequence[Mapping[str, Any]]) -> "TfidfRetriever":
        from sklearn.feature_extraction.text import TfidfVectorizer

        if not records:
            raise ValueError("empty retrieval corpus")
        self.records = sorted(records, key=lambda r: r["task_id"])
        self.vectorizer = TfidfVectorizer(ngram_range=self.ngram_range, min_df=1)
        self.matrix = self.vectorizer.fit_transform([model_text(r, self.view) for r in self.records])
        return self

    def query(self, records: Sequence[Mapping[str, Any]], chunk: int = 512) -> list[tuple[int, float]]:
        """``(index into self.records, cosine similarity)`` of the nearest training record per query."""
        import numpy as np

        out: list[tuple[int, float]] = []
        q = self.vectorizer.transform([model_text(r, self.view) for r in records])
        for start in range(0, q.shape[0], chunk):
            sims = (q[start:start + chunk] @ self.matrix.T).toarray()
            best = np.argmax(sims, axis=1)  # first maximum = smallest task_id on ties
            out.extend((int(i), float(sims[k, i])) for k, i in enumerate(best))
        return out


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    """95% Wilson score interval for a proportion k/n (``None`` when n = 0)."""
    if n == 0:
        return None, None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


# ----------------------------------------------------------------------------------- experiment
FIELDS = ["config", "pool", "view", "task_id", "task_family_id", "language", "source", "primary_slice", "slices",
          "style", "difficulty", "domain", "db_id", "nearest_train_id", "nearest_train_source", "nearest_same_db",
          "similarity", "em", "executable", "ex", "exec_ok", "fixtures_matched", "n_fixtures", "error_types"]


def _train_corpora() -> dict[str, dict[str, list[dict[str, Any]]]]:
    """``{language: {"general" | "finance": [records]}}`` from the training partition."""
    out: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for r in iter_curated(partition="train"):
        kind = (r.get("curation") or {}).get("pool", "").split("_")[0]
        out[r["language"]][kind].append(r)
    return out


def run_experiment(*, pools: Iterable[str] = tuple(POOLS), views: Iterable[str] = VIEWS, limit: int | None = None,
                   log: Callable[[str], None] = print) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Retrieve and score every test record (``limit``: first n test records per language, for smoke tests)."""
    t0 = time.time()
    corpora = _train_corpora()
    tests = sorted(iter_curated(partition="test"), key=lambda r: r["task_id"])
    rows: list[dict[str, Any]] = []
    with Scorer() as sc:
        for lang in ("sql", "python"):
            queries = [r for r in tests if r["language"] == lang]
            if limit:  # seeded sample so every source and slice is represented (smoke tests)
                queries = sorted(random.Random(f"{lang}:{limit}").sample(queries, min(limit, len(queries))),
                                 key=lambda r: r["task_id"])
            for pool in pools:
                corpus = [r for kind in POOLS[pool] for r in corpora[lang].get(kind, [])]
                for view in views:
                    t1 = time.time()
                    ret = TfidfRetriever(view).fit(corpus)
                    for rec, (i, sim) in zip(queries, ret.query(queries)):
                        nb = ret.records[i]
                        res = sc.score(rec, nb["reference"]["code"])
                        cur = rec.get("curation") or {}
                        rows.append({
                            "config": f"{pool}/{view}", "pool": pool, "view": view, "task_id": rec["task_id"],
                            "task_family_id": rec["task_family_id"], "language": lang, "source": _source_id(rec),
                            "primary_slice": cur.get("primary_slice"), "slices": ";".join(rec.get("eval_slices") or []),
                            "style": rec["intent"]["style"], "difficulty": rec.get("difficulty"),
                            "domain": rec.get("domain"), "db_id": rec["schema"].get("db_id"),
                            "nearest_train_id": nb["task_id"], "nearest_train_source": _source_id(nb),
                            "nearest_same_db": nb["schema"].get("db_id") == rec["schema"].get("db_id"),
                            "similarity": round(sim, 6), **res})
                    log(f"[retrieval] {lang:6s} {pool:7s} {view:13s} corpus {len(corpus):6,} queries "
                        f"{len(queries):5,} ({time.time() - t1:.1f}s; executions {sc.stats['executions']:,})")
        stats = dict(sc.stats)
    meta = {"runtime_s": round(time.time() - t0, 1), "scorer": stats,
            "corpus_sizes": {lang: {pool: sum(len(corpora[lang].get(k, [])) for k in POOLS[pool]) for pool in POOLS}
                             for lang in ("sql", "python")},
            "test_records": len(tests)}
    return rows, meta


def _rate(rows: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:
    vals = [r for r in rows if r[key] is not None]
    k = sum(1 for r in vals if r[key])
    lo, hi = wilson(k, len(vals))
    return {"n": len(vals), "k": k, "rate": (k / len(vals)) if vals else None, "ci95": [lo, hi]}


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate per configuration × slice/view × language (EX, exec_ok, EM) plus neighbour statistics."""
    by_cfg: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        by_cfg[r["config"]].append(r)
    out: dict[str, Any] = {"configs": {}}
    for cfg, rs in sorted(by_cfg.items()):
        groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for r in rs:
            for s in (r["slices"].split(";") if r["slices"] else []):
                groups[s].append(r)
            if r["executable"]:
                groups["all_executable"].append(r)
            groups["all_test"].append(r)
        table = {}
        for g, grs in groups.items():
            table[g] = {}
            for lang in ("all", "sql", "python"):
                sub = [r for r in grs if lang == "all" or r["language"] == lang]
                exe = [r for r in sub if r["executable"]]
                table[g][lang] = {"records": len(sub), "executable": len(exe), "ex": _rate(exe, "ex"),
                                  "exec_ok": _rate(exe, "exec_ok"), "em": _rate(sub, "em"),
                                  "same_db": _rate(sub, "nearest_same_db"),
                                  "any_fixture": _rate([{**r, "any": r["fixtures_matched"] > 0} for r in exe], "any"),
                                  "mean_fixture_match": (sum(r["fixtures_matched"] / r["n_fixtures"] for r in exe)
                                                         / len(exe)) if exe else None}
        exe = [r for r in rs if r["executable"]]
        out["configs"][cfg] = {
            "groups": table,
            "by_source": {s: _rate([r for r in exe if r["source"] == s], "ex")
                          for s in sorted({r["source"] for r in exe})},
            "neighbour_source": dict(Counter(r["nearest_train_source"] for r in rs)),
            "neighbour_same_db": _rate(rs, "nearest_same_db"),
            "error_types": dict(Counter(e.split(":")[0] for r in exe for e in r["error_types"].split(";") if e)),
            "similarity_median": sorted(r["similarity"] for r in rs)[len(rs) // 2] if rs else None,
        }
    return out


# ----------------------------------------------------------------------------------------- report
def _pct(x: float | None) -> str:
    return "–" if x is None else f"{100 * x:.1f}%"


def best_config(summary: Mapping[str, Any]) -> str:
    """Configuration with the highest EX on all executable test records; ties are broken by the share of
    programs that run without error, then by name. Reported only – no configuration is tuned on test data."""
    cfgs = summary["configs"]

    def key(c: str) -> tuple[float, float]:
        a = _exec_group(cfgs[c])["all"]
        return (a["ex"]["rate"] or 0.0, a["exec_ok"]["rate"] or 0.0)

    return max(sorted(cfgs), key=key)


def _exec_group(cfg_summary: Mapping[str, Any]) -> dict[str, Any]:
    """The ``all_executable`` group, or an empty one when no executable record was scored."""
    empty = {"records": 0, "executable": 0, "ex": _rate([], "ex"), "exec_ok": _rate([], "exec_ok"),
             "em": _rate([], "em"), "same_db": _rate([], "nearest_same_db"), "any_fixture": _rate([], "any"),
             "mean_fixture_match": None}
    return cfg_summary["groups"].get("all_executable") or {lang: dict(empty) for lang in ("all", "sql", "python")}


def render_findings(summary: Mapping[str, Any]) -> list[str]:
    """Data-driven reading of the results: every statement is computed from ``summary``."""
    cfgs = summary["configs"]
    best = best_config(summary)
    g = cfgs[best]["groups"]

    def cell(s: str, key: str, lang: str = "all") -> float | None:
        return g.get(s, {}).get(lang, {}).get(key, {}).get("rate")

    em_max = max((d["groups"]["all_test"]["all"]["em"]["rate"] or 0.0) for d in cfgs.values())
    em_k = max(d["groups"]["all_test"]["all"]["em"]["k"] for d in cfgs.values())
    out = [f"* **Exact recall.** The highest exact-match rate of any configuration on the v2.0 test partition is "
           f"{_pct(em_max)} ({em_k:,} records), consistent with the 1E guarantee that no test reference occurs in "
           f"training."]
    for s in ("in_distribution", "unseen_template", "unseen_schema", "paired_real_world"):
        if s in g:
            out.append(f"* **`{s}`** (`{best}`): EX {_pct(cell(s, 'ex'))} (SQL {_pct(cell(s, 'ex', 'sql'))}, "
                       f"Pandas {_pct(cell(s, 'ex', 'python'))}). The neighbour comes from the same database for "
                       f"{_pct(cell(s, 'same_db'))} of records; the copied program runs without error on every fixture "
                       f"for {_pct(cell(s, 'exec_ok'))} and matches the oracle on at least one fixture for "
                       f"{_pct(cell(s, 'any_fixture'))}.")
    per_pool = {}
    for pool in POOLS:
        cands = [c for c in cfgs if c.startswith(pool + "/")]
        if cands:
            c = best_config({"configs": {k: cfgs[k] for k in cands}})
            per_pool[pool] = (c, _exec_group(cfgs[c])["all"]["ex"]["rate"],
                              _exec_group(cfgs[c])["all"]["exec_ok"]["rate"])
    if per_pool:
        out.append("* **Retrieval corpus (RQ1 analogue).** Best EX on all executable records per corpus: "
                   + "; ".join(f"`{p}` {_pct(ex)} (runs without error {_pct(ok)}, `{c}`)"
                               for p, (c, ex, ok) in per_pool.items()) + ".")
    for pool in POOLS:
        a, b = cfgs.get(f"{pool}/intent"), cfgs.get(f"{pool}/intent_schema")
        if a and b:
            ea = _exec_group(a)["all"]["ex"]["rate"]
            eb = _exec_group(b)["all"]["ex"]["rate"]
            sa, sb = a["neighbour_same_db"]["rate"], b["neighbour_same_db"]["rate"]
            out.append(f"* **Schema-aware retrieval, `{pool}` corpus:** adding table and column names changes EX from "
                       f"{_pct(ea)} to {_pct(eb)} and the same-database neighbour rate from {_pct(sa)} to {_pct(sb)}.")
    return out


def _ci(d: Mapping[str, Any]) -> str:
    lo, hi = d["ci95"]
    return "–" if d["rate"] is None else f"{_pct(d['rate'])} [{_pct(lo)}, {_pct(hi)}]"


def render_report(summary: Mapping[str, Any], meta: Mapping[str, Any], root: Path) -> str:
    cfgs = summary["configs"]
    best = best_config(summary)
    v1 = read_json(root / "outputs" / "evaluation_report.json")
    audit = read_json(root / "reports" / "phase1a" / "dataset_audit_report.json")
    env = meta["environment"]
    lines = [
        "# Phase 2 – Experiment 1: TF-IDF retrieval baseline on curated v2.0",
        "",
        f"*Generated by `python -m fincode_synth.models.retrieval_v2` – commit `{env['git']['commit']}` "
        f"(code_dirty={env['git'].get('code_dirty')}), Python {env['python']}, SQLite {env['sqlite']}, "
        f"{env['generated_utc']}. Release `data/curated/v2.0` (content SHA-256 `{meta['content_sha256'][:16]}…`). "
        f"Every number below is read from `summary.json`; per-record outcomes are in `results.csv.gz`.*",
        "",
        "## 1. Question and set-up",
        "",
        "How well does *copying the most similar training program* do on the leakage-checked v2.0 benchmark? "
        "On the v1 split this baseline looked strong, because most v1 test items had an exact reference in "
        "training. The baseline involves no learning, so it measures how much of each slice can be solved by recall "
        "alone – the floor any fine-tuned model must beat.",
        "",
        "* **Retrieval text:** model input only (`common.records.model_input`): `intent` (request text) or "
        "`intent_schema` (request text plus the table and column names of the given schema). The v1 baseline "
        "also used `task_type`, a hidden label; it is not used here.",
        "* **Corpora:** training partition only, one language at a time – `general` (Spider; CoNaLa + MBPP), "
        "`finance` (FINCH + synthetic SQL; synthetic Pandas) and `all`. Sizes: "
        + "; ".join(f"{lang} " + ", ".join(f"{p} {n:,}" for p, n in d.items())
                    for lang, d in meta["corpus_sizes"].items()) + ".",
        "* **Vectoriser:** word 1–2-gram TF-IDF (as in v1), cosine similarity, ties to the smallest `task_id`.",
        f"* **Scoring:** every one of the {meta['test_records']:,} test records. *EX* (execution accuracy) = the "
        "retrieved program, run on every test fixture of the record (SQLite read-only; Pandas in the hardened "
        "sandbox), matches the stored independent-oracle output under the record's comparison rules. EX exists "
        "for the internal slices only; FINCH/Spider gold SQL has no database here and DS-1000 needs its own "
        "harness. *EM* = equal `code_norm`. 95% Wilson intervals in brackets; records of one task family "
        "(paraphrases, SQL/Pandas twins) are correlated, so the intervals are optimistic.",
        "",
        "## 2. Results by slice (best configuration and all configurations)",
        "",
        (f"Best configuration on all executable records: **`{best}`**."
         if len({(_exec_group(d)['all']['ex']['rate'] or 0) for d in cfgs.values()}) > 1 else
         f"All configurations tie on EX; the table shows **`{best}`**, the configuration whose copied programs run "
         f"without error most often (tie-break)."),
        "",
        "| slice / view | executable records | EX (SQL + Pandas) | EX SQL | EX Pandas | runs without error | ≥ 1 fixture matched | mean fixtures matched | EM |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    g = cfgs[best]["groups"]
    for s in (*SLICE_ORDER, "all_executable"):
        if s not in g:
            continue
        a = g[s]["all"]
        lines.append(f"| {s} | {a['executable']:,} of {a['records']:,} | {_ci(a['ex'])} | "
                     f"{_pct(g[s]['sql']['ex']['rate'])} | {_pct(g[s]['python']['ex']['rate'])} | "
                     f"{_pct(a['exec_ok']['rate'])} | {_pct(a['any_fixture']['rate'])} | {_pct(a['mean_fixture_match'])} | "
                     f"{_pct(a['em']['rate'])} |")
    lines += ["", "EX on all executable records, every configuration:", "",
              "| configuration | EX all | EX SQL | EX Pandas | in_distribution | unseen_template | unseen_schema | "
              "paired_real_world | runs without error | EM (all test) | neighbour on the same database |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for c, d in cfgs.items():
        gg = d["groups"]
        lines.append(
            f"| `{c}` | {_ci(_exec_group(d)['all']['ex'])} | {_pct(_exec_group(d)['sql']['ex']['rate'])} | "
            f"{_pct(_exec_group(d)['python']['ex']['rate'])} | "
            + " | ".join(_pct(gg.get(s, {}).get('all', {}).get('ex', {}).get('rate'))
                         for s in ("in_distribution", "unseen_template", "unseen_schema", "paired_real_world"))
            + f" | {_pct(_exec_group(d)['all']['exec_ok']['rate'])} | {_pct(gg['all_test']['all']['em']['rate'])} | "
            f"{_pct(d['neighbour_same_db']['rate'])} |")
    b = cfgs[best]
    v1o, v1s, v1p = v1["overall"], v1["by_language"]["sql"], v1["by_language"]["python"]
    lk = audit["evaluation_evidence"]["recomputed_exact_match_by_leakage"]
    lines += [
        "",
        "## 3. Comparison with the v1 result",
        "",
        "| | v1 split (committed `outputs/evaluation_report.json`) | v2.0 test, best configuration |",
        "|---|---|---|",
        f"| exact match, all | {_pct(v1o['exact_match'])} | {_pct(b['groups']['all_test']['all']['em']['rate'])} |",
        f"| exact match, SQL / Pandas | {_pct(v1s['exact_match'])} / {_pct(v1p['exact_match'])} | "
        f"{_pct(b['groups']['all_test']['sql']['em']['rate'])} / {_pct(b['groups']['all_test']['python']['em']['rate'])} |",
        f"| execution match (v1: SQL only, single fixture; v2.0: SQL + Pandas, every fixture vs oracle) | "
        f"{_pct(v1o.get('sql_execution_match'))} | {_pct(_exec_group(b)['all']['ex']['rate'])} |",
        "",
        f"The v1 numbers measure recall: {lk['all|reference_in_train']['n']:,} of {lk['all|all_test']['n']:,} v1 test "
        f"records have an exact reference in training, and the v1 baseline's exact match is "
        f"{lk['all|reference_in_train']['exact_match_pct']:.1f}% on those and {lk['all|reference_unseen']['exact_match_pct']:.1f}% "
        f"on the other {lk['all|reference_unseen']['n']:,} (`reports/phase1a/dataset_audit_report.json`, "
        "`evaluation_evidence`). On v2.0 no test record has its normalised reference in any training pool (1E "
        "leakage acceptance), so exact match is a direct check of that guarantee, and execution accuracy shows how "
        "much is still solvable by copying a *different* program that happens to produce the same output.",
        "",
        "## 4. Where the neighbours come from",
        "",
        "| configuration | neighbour sources (count) | same database as the test record | median similarity |",
        "|---|---|---|---|",
    ]
    for c, d in cfgs.items():
        srcs = ", ".join(f"{k} {v:,}" for k, v in sorted(d["neighbour_source"].items(), key=lambda kv: -kv[1]))
        lines.append(f"| `{c}` | {srcs} | {_pct(d['neighbour_same_db']['rate'])} | {d['similarity_median']:.3f} |")
    lines += ["", "Execution failures of the best configuration (per fixture run):", "",
              "| error type | fixture runs |", "|---|---|"]
    for k, v in sorted(b["error_types"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| {k} | {v:,} |")
    lines += [
        "",
        "## 5. Reading the result",
        "",
        *render_findings(summary),
        "",
        "## 6. Threats to validity",
        "",
        "* A non-learning baseline: it measures recall and schema overlap, not code generation.",
        "* Records of one family are correlated (up to six paraphrases and a SQL/Pandas twin), so effective sample "
        "sizes are smaller than the record counts and the Wilson intervals are optimistic.",
        "* EX is computed on the listed fixtures only (two or three per record, incl. an edge fixture), as for "
        "every model in Phase 2.",
        "* The external slice (FINCH reserved databases, DS-1000) is scored by EM only.",
        "",
        "## Appendix – reproduction",
        "",
        "```bash",
        "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.models.retrieval_v2 --out reports/phase2/retrieval_baseline",
        "```",
        "",
        f"Runtime {meta['runtime_s']} s; sandbox and SQL executions {meta['scorer'].get('executions', 0):,} "
        f"(cache hits {meta['scorer'].get('cache_hits', 0):,}). Environment: `requirements-phase2.txt`.",
    ]
    return "\n".join(lines) + "\n"


def write_outputs(rows: Sequence[Mapping[str, Any]], meta: dict[str, Any], out: Path, root: Path) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, FIELDS, lineterminator="\n")
    w.writeheader()
    for r in sorted(rows, key=lambda r: (r["config"], r["task_id"])):
        w.writerow({k: r[k] for k in FIELDS})
    with (out / "results.csv.gz").open("wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as gz:
        gz.write(buf.getvalue().encode("utf-8"))
    summary = summarise(rows)
    meta = {**meta, "content_sha256": load_manifest()["content_sha256"], "environment": environment()}
    write_json(out / "summary.json", {"meta": meta, **summary})
    write_text(out / "Retrieval_Baseline_Report.md", render_report(summary, meta, root))
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="TF-IDF retrieval baseline on curated v2.0 (Phase 2, experiment 1)")
    ap.add_argument("--out", type=Path, default=Path("reports/phase2/retrieval_baseline"))
    ap.add_argument("--pools", nargs="*", default=list(POOLS), choices=list(POOLS))
    ap.add_argument("--views", nargs="*", default=list(VIEWS), choices=list(VIEWS))
    ap.add_argument("--limit", type=int, default=None, help="first n test records per language (smoke test)")
    a = ap.parse_args(argv)
    cfg = load_config()
    rows, meta = run_experiment(pools=a.pools, views=a.views, limit=a.limit)
    summary = write_outputs(rows, meta, a.out, cfg.root)
    best = best_config(summary)
    ex = _exec_group(summary["configs"][best])["all"]["ex"]
    print(f"[retrieval] best {best}: EX {_pct(ex['rate'])} of {ex['n']:,} executable test records -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
