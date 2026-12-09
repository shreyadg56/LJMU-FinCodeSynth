"""Analysis of the CodeT5 experiments against RQ1–RQ4 (Phase 2, after Phase 1B).

Reads only saved artefacts – ``reports/phase2/codet5/scores/*.test.csv.gz`` (per-task scores),
``tuning.csv``, ``run_config.json``, the retrieval baseline ``reports/phase2/retrieval_baseline/results.csv.gz``
and the Phase 1A historical result – and writes ``summary.json``, ``results_tables.json`` (consumed by
the thesis evidence pack), ``figures/*.png``, ``error_log.{json,md}``, ``Experiments_Results_Report.md`` and
``reports/phase2/CodeT5_Experiments_Results.pdf``. Re-running it regenerates every headline number.

``PYTHONPATH=src python -m fincode_synth.models.codet5_analysis``
"""
from __future__ import annotations

import csv
import gzip
import html
import json
import re
import subprocess
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..benchmark.stats import mcnemar_exact, paired_bootstrap, wilson
from ..curation.load import iter_curated
from . import codet5_exp as E

OUT = E.OUT
CONFIGS = ("R0", "G-basic", "F-basic", "G-enh", "F-enh")
SLICES = ("in_distribution", "unseen_template", "unseen_schema", "paired_real_world", "paraphrase",
          "financial_edge_case")
LANGS = ("sql", "python", "all")
_T = ("True", "true", "1")


def _b(x: Any) -> bool:
    return str(x) in _T


def load_rows() -> dict[str, dict[str, dict[str, Any]]]:
    """``{config: {task_id: row}}`` for the test split; R0 = retrieval baseline (pool all, intent+schema)."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for c in CONFIGS[1:]:
        p = OUT / "scores" / f"{c}.test.csv.gz"
        if p.exists():
            out[c] = {r["task_id"]: r for r in E.read_scores(c, "test")}
    with gzip.open("reports/phase2/retrieval_baseline/results.csv.gz", "rt", encoding="utf-8") as f:
        out["R0"] = {r["task_id"]: {**r, "scorer": "v2_harness", "syntax_ok": None, "outcome": None}
                     for r in csv.DictReader(f) if r["config"] == "all/intent_schema"}
    out["R0"].update(r0_finch(out["R0"]))
    return out


def r0_finch(r0: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """R0 on FINCH re-scored by gold execution: its prediction is the reference code of the nearest
    training record (``nearest_train_id``), which retrieval_v2 records instead of the code itself."""
    cache = OUT / "scores" / "R0.finch.test.csv.gz"
    if not cache.exists():
        fsc = E._finch_scorer()
        if fsc is None:
            return {}
        need = {r["nearest_train_id"] for r in r0.values() if r["source"] == "finch"}
        code = {r["task_id"]: r["reference"]["code"] for r in iter_curated(partition="train") if r["task_id"] in need}
        rows = []
        for rec in iter_curated(partition="test", source="finch"):
            base = r0.get(rec["task_id"])
            if base is None:
                continue
            res = fsc.score(rec, code.get(base["nearest_train_id"], ""))
            rows.append({**{k: base[k] for k in ("task_id", "task_family_id", "language", "source", "primary_slice", "slices")},
                         **{k: res.get(k) for k in ("em", "syntax_ok", "executable", "ex", "exec_ok", "outcome")},
                         "scorer": "finch_gold"})
        with gzip.open(cache, "wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader(); w.writerows(rows)
    with gzip.open(cache, "rt", encoding="utf-8") as f:
        return {r["task_id"]: {**r, "syntax_ok": None} for r in csv.DictReader(f)}


def main_set(rows: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> list[str]:
    """Internal executable test tasks scored by every configuration (the shared comparison set)."""
    ids = None
    for c, rs in rows.items():
        s = {t for t, r in rs.items() if _b(r["executable"]) and r.get("scorer", "v2_harness") == "v2_harness"
             and r.get("source") != "finch"}
        ids = s if ids is None else ids & s
    return sorted(ids or [])


def rate(rs: Sequence[Mapping[str, Any]], key: str = "ex") -> dict[str, Any]:
    vals = [r for r in rs if r.get(key) not in (None, "")]
    k = sum(_b(r[key]) for r in vals)
    lo, hi = wilson(k, len(vals))
    return {"k": k, "n": len(vals), "rate": k / len(vals) if vals else None, "ci95": [lo, hi]}


def _sel(rs: Mapping[str, Mapping[str, Any]], ids: Iterable[str], lang: str) -> list[Mapping[str, Any]]:
    return [rs[t] for t in ids if t in rs and lang in ("all", rs[t]["language"])]


def paired(a: Mapping[str, Mapping[str, Any]], b: Mapping[str, Mapping[str, Any]], ids: Sequence[str], lang: str) -> dict[str, Any]:
    ids = [t for t in ids if t in a and t in b and lang in ("all", a[t]["language"])]
    xa, xb = [_b(a[t]["ex"]) for t in ids], [_b(b[t]["ex"]) for t in ids]
    if not ids:
        return {"n": 0}
    mc = mcnemar_exact(xa, xb)
    bs = paired_bootstrap(xa, xb, [a[t]["task_family_id"] for t in ids])
    return {"n": len(ids), "fc_a": sum(xa) / len(ids), "fc_b": sum(xb) / len(ids), "k_a": sum(xa), "k_b": sum(xb),
            "diff": (sum(xa) - sum(xb)) / len(ids), "mcnemar": mc, "bootstrap": bs}


def finch_constant_floor() -> dict[str, Any]:
    """Sanity floor on the FINCH slice: a constant query scored like a model prediction."""
    fsc = E._finch_scorer()
    if fsc is None:
        return {}
    recs = [r for r in iter_curated(partition="test", source="finch") if fsc.executable(r)]
    return {q: rate([fsc.score(r, q) for r in recs], "ex") for q in ("SELECT 0", "SELECT NULL", "SELECT 1")}


def target_cap(rows: Mapping[str, Mapping[str, Mapping[str, Any]]], ids: Sequence[str]) -> dict[str, Any]:
    """FC on shared-set tasks whose reference fits the 256-token target cap (labels and generation)."""
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(E.BASE_MODEL)
    want = set(ids)
    n_tok = {r["task_id"]: len(tok(r["reference"]["code"]).input_ids) for r in E.eval_records("test") if r["task_id"] in want}
    fits = [t for t in ids if n_tok[t] <= E.MAX_TGT]
    out: dict[str, Any] = {"cap": E.MAX_TGT, "n_shared": len(ids), "n_fit": len(fits),
                           "n_fit_by_lang": dict(Counter(rows["R0"][t]["language"] for t in fits)), "fc_fit": {}}
    for c, rs in rows.items():
        out["fc_fit"][c] = {lang: rate(_sel(rs, fits, lang), "ex") for lang in LANGS}
    return out


def train_code_structs() -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for r in iter_curated(partition="train"):
        cs = (r.get("keys") or {}).get("code_struct")
        if cs:
            out[r["language"]].add(cs)
    return out


# --------------------------------------------------------------------------------------- error log
CAUSES = (
    ("mixed_currency", "currency not separated or converted",
     lambda r, c: "currenc" in r["intent"]["text"].lower() and "currenc" not in c.lower()),
    ("gross_vs_net_margin", "margin or revenue basis (gross vs net) differs from the request",
     lambda r, c: "margin" in r["intent"]["text"].lower() or "net " in r["intent"]["text"].lower()),
    ("double_counted_join", "join fan-out may double-count amounts",
     lambda r, c: bool(re.search(r"\bjoin\b|\.merge\(", c, re.I)) and "mismatch:value" in (r.get("_outcome") or "")),
    ("grouping_or_grain", "output grain or grouping differs from the request",
     lambda r, c: (r.get("_outcome") or "").startswith(("mismatch:row_count", "mismatch:column"))),
    ("dates_or_nulls", "date window, period boundary or NULL handling",
     lambda r, c: "null" in (r.get("_outcome") or "") or bool(re.search(r"\d{4}-\d{2}-\d{2}", r["intent"]["text"]))),
)


def likely_cause(rec: Mapping[str, Any], code: str, outcome: str) -> tuple[str, str]:
    if outcome in ("syntax_error",):
        return "invalid_code", "generated code does not parse"
    if outcome in ("runtime_error", "policy_rejection", "timeout"):
        return "execution_failure", f"generated code fails at execution ({outcome})"
    r = dict(rec); r["_outcome"] = outcome
    for key, text, fn in CAUSES:
        if fn(r, code):
            return key, text
    return "other_logic", "other logic difference"


def build_error_log(cfg: str, rows: Mapping[str, Mapping[str, Any]], ids: Sequence[str], n_per: int = 3) -> list[dict[str, Any]]:
    from ..evaluation.v2_harness import Scorer
    preds = E.read_predictions(cfg, "test")
    recs = {r["task_id"]: r for r in E.eval_records("test") if r["task_id"] in set(ids)}
    buckets: dict[str, list[str]] = defaultdict(list)
    for t in ids:
        r = rows[t]
        if _b(r["ex"]):
            continue
        cause, _ = likely_cause(recs[t], preds.get(t, ""), r.get("outcome") or "")
        buckets[cause].append(t)
    out = []
    with Scorer(py_timeout_s=10.0) as sc:
        for cause in [c[0] for c in CAUSES] + ["other_logic", "execution_failure", "invalid_code"]:
            for t in sorted(buckets.get(cause, []), key=lambda x: (rows[x]["language"], x))[:n_per]:
                rec, code = recs[t], preds.get(t, "")
                tr = sc.trace(rec, code, max_rows=3)
                out.append({"config": cfg, "task_id": t, "language": rec["language"], "likely_cause": cause,
                            "likely_cause_text": likely_cause(rec, code, rows[t].get("outcome") or "")[1],
                            "failure_category": rows[t].get("outcome"), "prompt": E.build_prompt(rec, cfg.split("-")[1]),
                            "schema_tables": tr["schema_tables"], "generated_code": code,
                            "fixtures": tr["fixtures"], "slices": rows[t]["slices"]})
    counts = {k: len(v) for k, v in sorted(buckets.items())}
    return out, counts


# ------------------------------------------------------------------------------------------ main
def _pct(x: float | None, dp: int = 1) -> str:
    return "–" if x is None else f"{100 * x:.{dp}f}%"


def _fc_cell(d: Mapping[str, Any]) -> str:
    if not d.get("n"):
        return "–"
    lo, hi = d["ci95"]
    return f"{d['k']}/{d['n']} = {_pct(d['rate'])} [{_pct(lo)}, {_pct(hi)}]"


def analyse() -> dict[str, Any]:
    rows = load_rows()
    cfgs = [c for c in CONFIGS if c in rows]
    ids = main_set(rows)
    S: dict[str, Any] = {"configs": cfgs, "main_set": {"n": len(ids),
                         "definition": "internal executable test tasks (synthetic v2 + paired UCI/SEC) scored by every configuration"}}
    # headline
    head = {}
    for c in cfgs:
        head[c] = {lang: {"fc": rate(_sel(rows[c], ids, lang), "ex"), "em": rate(_sel(rows[c], ids, lang), "em"),
                          "sv": rate(_sel(rows[c], ids, lang), "syntax_ok") if c != "R0" else None,
                          "exec_ok": rate(_sel(rows[c], ids, lang), "exec_ok")} for lang in LANGS}
    S["headline"] = head
    # all test records: EM over everything, SV
    S["all_test"] = {c: {lang: {"em": rate([r for r in rows[c].values() if lang in ("all", r["language"])], "em"),
                                "sv": rate([r for r in rows[c].values() if lang in ("all", r["language"])], "syntax_ok")
                                if c != "R0" else None} for lang in LANGS} for c in cfgs}
    # FINCH external (gold execution)
    fin = {}
    for c in cfgs:
        fr = [r for r in rows[c].values() if r.get("source") == "finch" and r.get("split", "test") and
              r.get("scorer") == "finch_gold" and _b(r["executable"])]
        fin[c] = {"fc": rate(fr, "ex"), "em": rate([r for r in rows[c].values() if r.get("source") == "finch"], "em")}
    S["finch"] = fin
    S["finch_constant_floor"] = finch_constant_floor()
    S["target_cap"] = target_cap(rows, ids)
    # RQ1 / RQ3 paired comparisons
    comps = [("RQ1", "F-basic", "G-basic", "finance adaptation, basic schema"),
             ("RQ1", "F-enh", "G-enh", "finance adaptation, enhanced grounding"),
             ("RQ3", "G-enh", "G-basic", "grounding, general-data model"),
             ("RQ3", "F-enh", "F-basic", "grounding, finance-adapted model"),
             ("RQ3", "F-enh", "G-basic", "combined approach vs general basic"),
             ("baseline", "F-enh", "R0", "best-practice model vs retrieval")]
    S["comparisons"] = [{"rq": rq, "a": a, "b": b, "label": lab,
                         **{lang: paired(rows[a], rows[b], ids, lang) for lang in LANGS}}
                        for rq, a, b, lab in comps if a in rows and b in rows]
    fids = sorted(set.intersection(*[{t for t, r in rows[c].items() if r.get("scorer") == "finch_gold" and _b(r["executable"])}
                                     for c in cfgs]))
    S["finch_set"] = {"n": len(fids), "definition": "FINCH external test tasks whose gold SQL executes on a verified "
                      "database (all-NULL and scan-order-dependent golds excluded)"}
    S["comparisons_finch"] = [{"rq": rq, "a": a, "b": b, "label": lab, "sql": paired(rows[a], rows[b], fids, "sql")}
                              for rq, a, b, lab in comps if a in rows and b in rows]
    # RQ2 metric agreement
    rq2 = {}
    for c in cfgs:
        if c == "R0":
            continue
        rs = _sel(rows[c], ids, "all")
        rq2[c] = {"sv_true": sum(_b(r["syntax_ok"]) for r in rs), "em_true": sum(_b(r["em"]) for r in rs),
                  "fc_true": sum(_b(r["ex"]) for r in rs), "n": len(rs),
                  "fc_true_em_false": sum(_b(r["ex"]) and not _b(r["em"]) for r in rs),
                  "em_true_fc_false": sum(_b(r["em"]) and not _b(r["ex"]) for r in rs),
                  "sv_true_ran_wrong": sum(_b(r["syntax_ok"]) and _b(r["exec_ok"]) and not _b(r["ex"]) for r in rs),
                  "sv_true_failed_exec": sum(_b(r["syntax_ok"]) and not _b(r["exec_ok"]) for r in rs),
                  "outcomes": dict(Counter((r.get("outcome") or "").split(":")[0] + (":" + r["outcome"].split(":")[1]
                                   if (r.get("outcome") or "").startswith("mismatch:") else "") for r in rs))}
    S["rq2"] = rq2
    # RQ4 robustness: slices, code shape, task category
    tcs = train_code_structs()
    rob: dict[str, Any] = {}
    for c in cfgs:
        d: dict[str, Any] = {}
        for sl in SLICES:
            d[sl] = {lang: rate([r for r in _sel(rows[c], ids, lang) if sl in r["slices"].split(";")], "ex") for lang in LANGS}
        if c != "R0":
            seen = [r for r in _sel(rows[c], ids, "all") if r.get("code_struct") in tcs[r["language"]]]
            unseen = [r for r in _sel(rows[c], ids, "all") if r.get("code_struct") not in tcs[r["language"]]]
            d["code_shape_seen"], d["code_shape_new"] = rate(seen, "ex"), rate(unseen, "ex")
            cats = sorted({r.get("task_category") or "" for r in _sel(rows[c], ids, "all")})
            d["by_category"] = {k: rate([r for r in _sel(rows[c], ids, "all") if r.get("task_category") == k], "ex") for k in cats}
            d["prompt_truncated"] = rate(list(rows[c].values()), "prompt_truncated")
        ins, uns = d["in_distribution"]["all"], d["unseen_schema"]["all"]
        d["GD_schema"] = (ins["rate"] - uns["rate"]) if ins["n"] and uns["n"] else None
        rob[c] = d
    S["robustness"] = rob
    # tuning, run config, training curves
    tp = OUT / "tuning.csv"
    S["tuning"] = list(csv.DictReader(tp.open())) if tp.exists() else []
    rc = OUT / "run_config.json"
    S["run_config"] = json.loads(rc.read_text()) if rc.exists() else {}
    S["training"] = {g: json.loads((OUT / f"train_{g}.json").read_text()) for g in ("basic", "enh")
                     if (OUT / f"train_{g}.json").exists()}
    S["phase1a_historical"] = {"note": "v1 retrieval baseline on the shipped v1 split (in-template, leakage-affected); "
                               "reported separately, not comparable", "source": "reports/phase2/v1_retrieval_baseline/evaluation_report.json"}
    try:
        t1 = json.loads(Path("reports/phase2/v1_retrieval_baseline/evaluation_report.json").read_text())
        S["phase1a_historical"]["overall"] = t1.get("overall")
    except FileNotFoundError:
        pass
    # error log on the best model
    models = [c for c in cfgs if c != "R0"]
    best = max(models, key=lambda c: (head[c]["all"]["fc"]["rate"] or 0, head[c]["all"]["exec_ok"]["rate"] or 0, c == "F-enh"))
    S["best_model"] = best
    log, counts = build_error_log(best, rows[best], ids)
    S["error_causes"] = {"config": best, "counts": counts}
    (OUT / "error_log.json").write_text(json.dumps(log, indent=1, ensure_ascii=False, default=str) + "\n")
    # examples for RQ2: different code, right result; valid code, wrong result
    ex_right, ex_wrong = [], []
    preds = {c: E.read_predictions(c, "test") for c in models}
    for c in models:
        for t in ids:
            r = rows[c][t]
            if _b(r["ex"]) and not _b(r["em"]) and len(ex_right) < 3:
                ex_right.append({"config": c, "task_id": t, "language": r["language"], "generated_code": preds[c].get(t)})
            if _b(r["syntax_ok"]) and _b(r["exec_ok"]) and not _b(r["ex"]) and len(ex_wrong) < 3 and r["slices"] \
                    and "financial_edge_case" in r["slices"]:
                ex_wrong.append({"config": c, "task_id": t, "language": r["language"], "outcome": r["outcome"],
                                 "generated_code": preds[c].get(t)})
    S["rq2_examples"] = {"different_code_right_result": ex_right, "valid_code_financially_wrong": ex_wrong}
    (OUT / "summary.json").write_text(json.dumps(S, indent=1, default=str) + "\n")
    return S


# ------------------------------------------------------------------------------------- rendering
def figures(S: Mapping[str, Any]) -> list[dict[str, str]]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fd = OUT / "figures"
    fd.mkdir(parents=True, exist_ok=True)
    cfgs = S["configs"]
    figs = []
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    w = 0.8 / 3
    top = max([100 * (S["headline"][c][lang]["fc"]["rate"] or 0) for c in cfgs for lang in LANGS] + [1.0]) * 1.2
    ax.set_ylim(0, top)
    for i, lang in enumerate(LANGS):
        v = [100 * (S["headline"][c][lang]["fc"]["rate"] or 0) for c in cfgs]
        ax.bar([x + i * w for x in range(len(cfgs))], v, w, label=lang)
        for x, y in zip(range(len(cfgs)), v):
            ax.text(x + i * w, y + top * 0.01, f"{y:.1f}", ha="center", fontsize=7)
    ax.set_xticks([x + w for x in range(len(cfgs))], cfgs)
    ax.set_ylabel("Functional correctness (%)"); ax.legend(fontsize=8)
    ax.set_title(f"Top-1 functional correctness on the shared test set (n = {S['main_set']['n']})", fontsize=9)
    fig.tight_layout(); fig.savefig(fd / "fc_by_config.png", dpi=180); plt.close(fig)
    figs.append({"id": "F1", "title": "Functional correctness by configuration and language", "path": "reports/phase2/codet5/figures/fc_by_config.png",
                 "note": "Top-1, every required fixture must match; rejections, timeouts and errors count as failures."})
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    w = 0.8 / len(cfgs)
    for i, c in enumerate(cfgs):
        v = [100 * (S["robustness"][c][sl]["all"]["rate"] or 0) for sl in SLICES]
        ax.bar([x + i * w for x in range(len(SLICES))], v, w, label=c)
    ax.set_xticks([x + 0.4 - w / 2 for x in range(len(SLICES))], [s.replace("_", "\n") for s in SLICES], fontsize=7)
    ax.set_ylabel("Functional correctness (%)"); ax.legend(fontsize=7, ncol=5)
    ax.set_title("Robustness: functional correctness by evaluation slice", fontsize=9)
    fig.tight_layout(); fig.savefig(fd / "fc_by_slice.png", dpi=180); plt.close(fig)
    figs.append({"id": "F2", "title": "Functional correctness by evaluation slice", "path": "reports/phase2/codet5/figures/fc_by_slice.png",
                 "note": "Slices overlap (a task can belong to several); sample sizes are in Table T6."})
    models = [c for c in cfgs if c != "R0"]
    cats = sorted({k for c in models for k in S["rq2"][c]["outcomes"]})
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    bottom = [0.0] * len(models)
    for k in cats:
        v = [100 * S["rq2"][c]["outcomes"].get(k, 0) / S["rq2"][c]["n"] for c in models]
        ax.bar(models, v, bottom=bottom, label=k or "n/a")
        bottom = [b + x for b, x in zip(bottom, v)]
    ax.set_ylabel("% of tasks"); ax.legend(fontsize=6.5, bbox_to_anchor=(1.01, 1), loc="upper left")
    ax.set_title("Outcome categories of the first candidate (shared test set)", fontsize=9)
    fig.tight_layout(); fig.savefig(fd / "outcomes.png", dpi=180); plt.close(fig)
    figs.append({"id": "F3", "title": "Outcome categories by configuration", "path": "reports/phase2/codet5/figures/outcomes.png",
                 "note": "Precedence: syntax_error > policy_rejection > timeout > runtime_error > mismatch:<code> > pass."})
    tr = S.get("training") or {}
    if tr:
        fig, ax = plt.subplots(figsize=(7.5, 3.0))
        for g, res in tr.items():
            for tag in ("G", "F"):
                h = res["history"][tag]
                ax.plot([x["step"] for x in h], [x["train_loss"] for x in h], label=f"{tag}-{g}")
        ax.axvline(next(iter(tr.values()))["shared_steps"], color="#999", ls="--", lw=0.8)
        ax.set_xlabel("update step"); ax.set_ylabel("training loss"); ax.legend(fontsize=7)
        ax.set_title("Training loss (dashed line: F switches to finance data)", fontsize=9)
        fig.tight_layout(); fig.savefig(fd / "training_loss.png", dpi=180); plt.close(fig)
        figs.append({"id": "F4", "title": "Training loss curves", "path": "reports/phase2/codet5/figures/training_loss.png",
                     "note": "Matched budget: F shares G's first half and is trained on finance data for the second half."})
    return figs


def _p_str(p: float | None) -> str:
    return "–" if p is None else (f"{p:.3g}" if p >= 0.001 else "<0.001")


def tables(S: Mapping[str, Any]) -> list[dict[str, Any]]:
    cfgs = S["configs"]
    T = []
    rc = S.get("run_config") or {}
    tr = rc.get("training") or {}
    T.append({"id": "T1", "title": "Run configuration (matched across model configurations)",
              "columns": ["setting", "value"],
              "rows": [[k, str(v)] for k, v in [
                  ("base model", f"{rc.get('base_model')} ({rc.get('base_model_provenance')})"),
                  ("update steps / F shared general steps", f"{tr.get('steps')} / {tr.get('shared_general_steps_for_F')}"),
                  ("batch size / learning rate", f"{tr.get('batch_size')} / {tr.get('learning_rate')}"),
                  ("optimiser / schedule", f"{tr.get('optimizer')} / {tr.get('schedule')}"),
                  ("max source / target tokens", f"{tr.get('max_source_tokens')} / {tr.get('max_target_tokens')}"),
                  ("seed / precision", f"{tr.get('seed')} / {tr.get('precision')}"),
                  ("decoding", "greedy, first candidate only, no test-based selection"),
                  ("data", f"curated {rc.get('data', {}).get('curated_version')} sha256 {str(rc.get('data', {}).get('content_sha256'))[:16]}…"),
                  ("hardware", f"{(rc.get('hardware') or {}).get('chip')}, {(rc.get('hardware') or {}).get('memory_gb')} GB, {(rc.get('hardware') or {}).get('device')}"),
                  ("code version", str(((rc.get('environment') or {}).get('git') or {}).get('commit', ''))[:12])]],
              "note": "From reports/phase2/codet5/run_config.json."})
    T.append({"id": "T2", "title": "Tuning sweep (validation only; every trial recorded)",
              "columns": ["trial", "lr", "steps", "G val loss", "F val loss", "val FC (all)", "val FC k/n", "runtime s", "status"],
              "rows": [[t.get("trial"), t.get("lr"), t.get("steps"), t.get("G_val_loss", "–"), t.get("F_val_loss", "–"),
                        _pct(float(t["val_fc_all"])) if t.get("val_fc_all") not in (None, "") else "–",
                        f"{t.get('val_fc_k', '–')}/{t.get('val_fc_n', '–')}", t.get("runtime_s"), t.get("status")]
                       for t in S.get("tuning") or []],
              "note": "Selection rule: highest validation FC, ties broken by lower F validation loss (tuning_selection.json). "
                      "All trials scored 0 validation FC, so the tie-break chose the learning rate."})
    tc = S.get("target_cap") or {}
    if tc:
        T.append({"id": "T3b", "title": f"FC on shared-set tasks whose reference fits the {tc['cap']}-token target cap "
                                         f"(n = {tc['n_fit']} of {tc['n_shared']})",
                  "columns": ["config", "SQL FC", "Python FC", "All FC [95% Wilson]"],
                  "rows": [[c, _fc_cell(tc["fc_fit"][c]["sql"]), _fc_cell(tc["fc_fit"][c]["python"]), _fc_cell(tc["fc_fit"][c]["all"])]
                           for c in cfgs],
                  "note": "Longer references are truncated in training labels and cannot be generated in full under the cap "
                          "(known limitation, run_config.json)."})
    T.append({"id": "T3", "title": f"Headline: top-1 functional correctness on the shared test set (n = {S['main_set']['n']})",
              "columns": ["config", "SQL FC", "Python FC", "All FC [95% Wilson]", "SV (all)", "EM (all)"],
              "rows": [[c, _fc_cell(S["headline"][c]["sql"]["fc"]), _fc_cell(S["headline"][c]["python"]["fc"]),
                        _fc_cell(S["headline"][c]["all"]["fc"]),
                        _pct((S["headline"][c]["all"]["sv"] or {}).get("rate")) if S["headline"][c]["all"]["sv"] else "–",
                        _pct(S["headline"][c]["all"]["em"]["rate"])] for c in cfgs],
              "note": "Shared set = internal executable test tasks scored by every configuration. R0 = training-only TF-IDF retrieval."})
    rows = []
    for cp in S["comparisons"]:
        for lang in LANGS:
            d = cp[lang]
            if not d.get("n"):
                continue
            bs = d["bootstrap"]
            rows.append([cp["rq"], f"{cp['a']} vs {cp['b']}", lang, d["n"], f"{d['k_a']} vs {d['k_b']}",
                         f"{100 * d['diff']:+.1f} pp", f"[{100 * bs['ci_low']:+.1f}, {100 * bs['ci_high']:+.1f}]",
                         f"{d['mcnemar']['only_a']}/{d['mcnemar']['only_b']}", _p_str(d["mcnemar"].get("p_value"))])
    T.append({"id": "T4", "title": "Paired comparisons (same tasks): RQ1 finance adaptation, RQ3 grounding",
              "columns": ["RQ", "comparison", "lang", "n", "passes", "Δ FC", "95% cluster bootstrap", "discordant a/b", "McNemar p"],
              "rows": rows, "note": "Bootstrap clusters = task families (language versions and paraphrases resampled together)."})
    rows_f = []
    for cp in S.get("comparisons_finch", []):
        d = cp["sql"]
        if d.get("n"):
            bs = d["bootstrap"]
            rows_f.append([cp["rq"], f"{cp['a']} vs {cp['b']}", d["n"], f"{d['k_a']} vs {d['k_b']}", f"{100 * d['diff']:+.1f} pp",
                           f"[{100 * bs['ci_low']:+.1f}, {100 * bs['ci_high']:+.1f}]", f"{d['mcnemar']['only_a']}/{d['mcnemar']['only_b']}",
                           _p_str(d["mcnemar"].get("p_value"))])
    T.append({"id": "T4b", "title": f"Paired comparisons on the FINCH external SQL slice (gold execution, n = {S['finch_set']['n']})",
              "columns": ["RQ", "comparison", "n", "passes", "Δ FC", "95% cluster bootstrap", "discordant a/b", "McNemar p"],
              "rows": rows_f, "note": "FINCH gold SQL is weakly labelled (EXPLAIN-validated, then executed); see reports/phase2/finch_gold/."})
    T.append({"id": "T5", "title": "RQ2: syntax validity, exact match and functional correctness on the same predictions",
              "columns": ["config", "n", "SV", "EM", "FC", "FC but not EM", "EM but not FC", "valid & ran, wrong result", "valid, failed to run"],
              "rows": [[c, d["n"], d["sv_true"], d["em_true"], d["fc_true"], d["fc_true_em_false"], d["em_true_fc_false"],
                        d["sv_true_ran_wrong"], d["sv_true_failed_exec"]] for c, d in S["rq2"].items()],
              "note": "Counts of tasks on the shared test set."})
    T.append({"id": "T6", "title": "RQ4 robustness: FC by slice (all languages; k/n)",
              "columns": ["slice"] + list(cfgs),
              "rows": [[sl] + [f"{S['robustness'][c][sl]['all']['k']}/{S['robustness'][c][sl]['all']['n']}"
                               f" ({_pct(S['robustness'][c][sl]['all']['rate'])})" for c in cfgs] for sl in SLICES]
                      + [["code shape seen in train"] + [f"{S['robustness'][c]['code_shape_seen']['k']}/{S['robustness'][c]['code_shape_seen']['n']}"
                                                         if c != "R0" else "–" for c in cfgs],
                         ["code shape new"] + [f"{S['robustness'][c]['code_shape_new']['k']}/{S['robustness'][c]['code_shape_new']['n']}"
                                               if c != "R0" else "–" for c in cfgs],
                         ["GD = FC(in-dist) − FC(unseen schema)"] + [f"{100 * S['robustness'][c]['GD_schema']:+.1f} pp"
                                                                     if S['robustness'][c]['GD_schema'] is not None else "–" for c in cfgs]],
              "note": "Slices overlap. Paraphrase and financial_edge_case are views over the other slices."})
    T.append({"id": "T7", "title": "FINCH external slice (gold SQL executed on verified databases) and EM over all test records",
              "columns": ["config", "FINCH FC (gold-executable)", "FINCH EM", "EM all test (SQL)", "EM all test (Python)"],
              "rows": [[c, _fc_cell(S["finch"][c]["fc"]), _fc_cell(S["finch"][c]["em"]),
                        _pct(S["all_test"][c]["sql"]["em"]["rate"]), _pct(S["all_test"][c]["python"]["em"]["rate"])] for c in cfgs]
                      + [[f"constant floor: {q}", _fc_cell(d), "–", "–", "–"] for q, d in (S.get("finch_constant_floor") or {}).items()],
              "note": "FINCH labels are weak (EXPLAIN-validated gold SQL); degenerate golds (empty, all-NULL, all-zero) and "
                      "scan-order-dependent golds are excluded from execution scoring; see reports/phase2/finch_gold/."})
    ec = S["error_causes"]
    T.append({"id": "T8", "title": f"Observed error causes for {ec['config']} (failed tasks on the shared set; heuristic, author to confirm)",
              "columns": ["likely cause", "tasks"], "rows": [[k, v] for k, v in sorted(ec["counts"].items(), key=lambda x: -x[1])],
              "note": "Worked cases with prompt, schema, generated code, expected and actual outputs: error_log.md."})
    h = S.get("phase1a_historical", {})
    o = h.get("overall") or {}
    T.append({"id": "T9", "title": "Historical Phase 1A result (reported separately; not comparable)",
              "columns": ["result", "value", "note"],
              "rows": [["v1 retrieval baseline, shipped v1 split, exact match", _pct((o.get("exact_match") or {}).get("rate")
                        if isinstance(o.get("exact_match"), dict) else o.get("exact_match")), h.get("note", "")]],
              "note": h.get("source", "")})
    return T


def render_error_log_md(log: Sequence[Mapping[str, Any]]) -> str:
    out = ["# Observed error log (actual predictions, shared test set)", "",
           "Likely causes are assigned by a transparent heuristic (`codet5_analysis.likely_cause`) and must be "
           "confirmed by the author. Each case shows the request and schema the model saw, the generated code, "
           "and the expected vs actual output per fixture.", ""]
    for i, e in enumerate(log, 1):
        out += [f"## {i}. {e['task_id']} ({e['language']}, {e['config']}) – {e['likely_cause']}", "",
                f"* failure category: `{e['failure_category']}`; likely cause: {e['likely_cause_text']}; slices: {e['slices']}",
                f"* schema tables: {', '.join(e['schema_tables'])}", "", "Prompt (model input):", "", "```text",
                e["prompt"][:1500], "```", "", "Generated code:", "", "```" + ("sql" if e["language"] == "sql" else "python"),
                e["generated_code"][:1500], "```", ""]
        for fx in e["fixtures"]:
            out += [f"* fixture `{fx['fixture_id']}` → `{fx['outcome']}` {str(fx.get('detail') or '')[:300]}",
                    f"  * expected: `{json.dumps(fx.get('expected'), default=str)[:400]}`",
                    f"  * actual: `{json.dumps(fx.get('predicted'), default=str)[:400]}`"]
        out.append("")
    return "\n".join(out) + "\n"


def render_html(S: Mapping[str, Any], T: Sequence[Mapping[str, Any]], F: Sequence[Mapping[str, Any]],
                findings: Sequence[str]) -> str:
    e = lambda s: html.escape(str(s))
    parts = ["<html><head><meta charset='utf-8'><style>",
             "@page{size:A4;margin:16mm 14mm} body{font:10pt/1.4 Georgia,serif;color:#111} h1{color:#1f4e79;font-size:18pt}"
             "h2{color:#1f4e79;border-bottom:1px solid #1f4e79;font-size:13pt;margin-top:7mm}"
             "table{border-collapse:collapse;width:100%;font-size:8.2pt;margin:2mm 0 4mm;break-inside:avoid}"
             "th,td{border:1px solid #bbb;padding:1mm 1.4mm;vertical-align:top}th{background:#eaf0f6;text-align:left}"
             "caption{caption-side:top;text-align:left;font-weight:bold;padding-bottom:1mm}"
             "img{width:100%;max-width:170mm}figure{break-inside:avoid;margin:3mm 0}figcaption{font-size:8.5pt}"
             "pre{font:7.6pt Menlo,monospace;background:#f6f8fa;border:1px solid #d0d7de;padding:2mm;white-space:pre-wrap;break-inside:avoid}"
             ".note{font-size:8.5pt;color:#444}.box{background:#fff8e6;border:1px solid #e0c36c;padding:2mm 3mm}",
             "</style></head><body>",
             "<h1>FinCodeSynth – CodeT5 experiments: measured results</h1>",
             f"<p class='note'>Generated from saved artefacts by <code>python -m fincode_synth.models.codet5_analysis</code>. "
             f"Shared test set n = {S['main_set']['n']} ({e(S['main_set']['definition'])}). "
             "All numbers regenerate from reports/phase2/codet5/.</p>",
             "<div class='box'><b>Scope and integrity note.</b> Evidence for the author's results chapter. "
             "Interpretation and thesis prose are the author's own work.</div>",
             "<h2>Key measured findings</h2><ul>" + "".join(f"<li>{e(f)}</li>" for f in findings) + "</ul>"]
    figs = {f["id"]: f for f in F}
    order = ["T1", "T2", "T3", "T3b", "F1", "T4", "T4b", "T5", "F3", "T6", "F2", "T7", "T8", "F4", "T9"]
    tab = {t["id"]: t for t in T}
    for k in order:
        if k in tab:
            t = tab[k]
            parts.append(f"<table><caption>Table {t['id']}. {e(t['title'])}</caption><thead><tr>"
                         + "".join(f"<th>{e(c)}</th>" for c in t["columns"]) + "</tr></thead><tbody>"
                         + "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in t["rows"])
                         + f"</tbody></table><p class='note'>{e(t.get('note', ''))}</p>")
        elif k in figs:
            f = figs[k]
            parts.append(f"<figure><img src='{Path(f['path']).resolve().as_uri()}'><figcaption>Figure {f['id']}. "
                         f"{e(f['title'])}. {e(f['note'])}</figcaption></figure>")
    ex = S.get("rq2_examples", {})
    parts.append("<h2>RQ2 cases from the actual predictions</h2>")
    for title, key in (("Different code, right result (FC pass, EM fail)", "different_code_right_result"),
                       ("Valid code, financially wrong result (financial edge-case slice)", "valid_code_financially_wrong")):
        parts.append(f"<h3>{e(title)}</h3>")
        if not ex.get(key):
            parts.append("<p class='note'>No such case in the predictions.</p>")
        for c in ex.get(key, []):
            parts.append(f"<p class='note'>{e(c['config'])} · {e(c['task_id'])} · {e(c.get('outcome') or 'pass')}</p>"
                         f"<pre>{e((c.get('generated_code') or '')[:900])}</pre>")
    parts.append("<h2>End-to-end traces and error log</h2><p class='note'>Per configuration and language, the first passing and "
                 "the first failing trace where they exist "
                 "(request, supplied schema, generated code, expected and actual outputs, evaluator decision): "
                 "reports/phase2/codet5/traces/. Observed error log with worked cases: reports/phase2/codet5/error_log.md.</p>")
    parts.append("</body></html>")
    return "\n".join(parts)


def findings_text(S: Mapping[str, Any]) -> list[str]:
    f = []
    h = S["headline"]
    for c in S["configs"]:
        d = h[c]["all"]["fc"]
        f.append(f"{c}: FC {d['k']}/{d['n']} = {_pct(d['rate'])} (95% CI {_pct(d['ci95'][0])}–{_pct(d['ci95'][1])}); "
                 f"SQL {_pct(h[c]['sql']['fc']['rate'])}, Python {_pct(h[c]['python']['fc']['rate'])}.")
    for cp in S["comparisons"]:
        d = cp["all"]
        if d.get("n"):
            p = d["mcnemar"].get("p_value")
            bs = d["bootstrap"]
            supported = p is not None and p < 0.05 and (bs["ci_low"] > 0 or bs["ci_high"] < 0)
            verdict = ("improvement" if d["diff"] > 0 else "regression") if supported else "inconclusive"
            f.append(f"{cp['rq']} {cp['a']} vs {cp['b']} ({cp['label']}): Δ FC {100 * d['diff']:+.1f} pp on {d['n']} paired tasks, "
                     f"McNemar p {_p_str(p)}, cluster-bootstrap 95% CI [{100 * bs['ci_low']:+.1f}, {100 * bs['ci_high']:+.1f}] pp "
                     f"→ {verdict} (protocol rule: p < 0.05 and CI excludes 0).")
    tc = S.get("target_cap") or {}
    if tc:
        f.append(f"Target cap: {tc['n_shared'] - tc['n_fit']} of {tc['n_shared']} shared-set references exceed {tc['cap']} tokens; "
                 "on the " + str(tc["n_fit"]) + " that fit, FC is " + ", ".join(
                     f"{c} {tc['fc_fit'][c]['all']['k']}/{tc['fc_fit'][c]['all']['n']}" for c in S["configs"]) + ".")
    fl = S.get("finch_constant_floor") or {}
    if fl:
        f.append("FINCH constant-query floor: " + ", ".join(f"{q} {d['k']}/{d['n']}" for q, d in fl.items()) + ".")
    for cp in S.get("comparisons_finch", []):
        d = cp["sql"]
        if d.get("n"):
            p, bs = d["mcnemar"].get("p_value"), d["bootstrap"]
            supported = p is not None and p < 0.05 and (bs["ci_low"] > 0 or bs["ci_high"] < 0)
            verdict = ("improvement" if d["diff"] > 0 else "regression") if supported else "inconclusive"
            f.append(f"FINCH SQL slice, {cp['a']} vs {cp['b']}: {d['k_a']} vs {d['k_b']} passes of {d['n']} "
                     f"(Δ {100 * d['diff']:+.1f} pp, McNemar p {_p_str(p)}, CI [{100 * bs['ci_low']:+.1f}, {100 * bs['ci_high']:+.1f}] pp) → {verdict}.")
    return f


def build_pdf(html_text: str, pdf: Path) -> None:
    hp = OUT / "Experiments_Results.html"
    hp.write_text(html_text, encoding="utf-8")
    with tempfile.TemporaryDirectory() as prof:
        subprocess.run(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--headless=new", "--disable-gpu",
                        "--no-pdf-header-footer", "--allow-file-access-from-files", f"--user-data-dir={prof}",
                        f"--print-to-pdf={pdf.resolve()}", hp.resolve().as_uri()], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)


def main() -> int:
    S = analyse()
    F = figures(S)
    T = tables(S)
    fnd = findings_text(S)
    (OUT / "results_tables.json").write_text(json.dumps({"generated_from": "reports/phase2/codet5 (codet5_analysis)",
                                                         "tables": T, "figures": F, "findings": fnd}, indent=1, default=str) + "\n")
    log = json.loads((OUT / "error_log.json").read_text())
    (OUT / "error_log.md").write_text(render_error_log_md(log), encoding="utf-8")
    md = ["# CodeT5 experiments – measured results", "", "Regenerate: `PYTHONPATH=src python -m fincode_synth.models.codet5_analysis`.", "",
          "## Key findings", ""] + [f"* {x}" for x in fnd] + [""]
    for t in T:
        md += [f"## Table {t['id']}. {t['title']}", "", "| " + " | ".join(t["columns"]) + " |",
               "|" + "---|" * len(t["columns"])] + ["| " + " | ".join(str(c) for c in r) + " |" for r in t["rows"]] + ["", t.get("note", ""), ""]
    md += [f"![{f['title']}](figures/{Path(f['path']).name})" for f in F]
    (OUT / "Experiments_Results_Report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    build_pdf(render_html(S, T, F, fnd), Path("reports/phase2/CodeT5_Experiments_Results.pdf"))
    print("\n".join(fnd))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
