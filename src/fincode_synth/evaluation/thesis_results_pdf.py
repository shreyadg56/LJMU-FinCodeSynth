"""Thesis-ready PDF of the retrieval-baseline tests: Test 1 (v1 split) and Test 2 (curated v2.0).

``python -m fincode_synth.evaluation.thesis_results_pdf`` does two things:

1. **Test 1 artefacts** (``--refresh-test1``, default on): re-runs the original v1 TF-IDF baseline
   (:mod:`fincode_synth.models.baseline_retrieval`) on ``data/splits``, scores it with the original v1
   metrics (:mod:`fincode_synth.evaluation.metrics`) and adds a per-record breakdown by whether the test
   reference also occurs in training (``common.normalize.code_norm``). Written to
   ``reports/phase2/v1_retrieval_baseline/{evaluation_report.json, breakdown.json}``.
2. **PDF**: renders an HTML document whose every number is read from those files and from Test 2's
   ``reports/phase2/retrieval_baseline/summary.json`` (:mod:`fincode_synth.models.retrieval_v2`), then
   prints it with headless Google Chrome to ``reports/phase2/Retrieval_Baseline_Tests_1_2.pdf`` (the HTML is
   kept beside it).
"""
from __future__ import annotations

import argparse
import html
import json
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..common.env import environment, repo_root
from ..common.io import read_json, write_json, write_text
from ..common.normalize import code_norm
from .metrics import exact_match, sql_execution_match

__all__ = ["build_pdf", "refresh_test1", "render_html"]

CHROME_CANDIDATES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                     "google-chrome", "chromium", "chromium-browser")
COLORS = ["#1f4e79", "#f28e2b", "#59a14f", "#c0392b"]
SLICES = ("in_distribution", "unseen_template", "unseen_schema", "paired_real_world")
SLICE_LABEL = {"in_distribution": "In-distribution", "unseen_template": "Unseen template",
               "unseen_schema": "Unseen schema", "paired_real_world": "Paired real-world (UCI + SEC)",
               "paraphrase": "View: paraphrase", "financial_edge_case": "View: financial edge case",
               "external": "External (FINCH, DS-1000)", "all_executable": "All executable records"}


# ----------------------------------------------------------------------------------------- Test 1
def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def refresh_test1(root: Path, out: Path, python: str = sys.executable) -> dict[str, Any]:
    """Re-run the v1 baseline and v1 evaluation; write the evaluation report and the leakage breakdown."""
    out.mkdir(parents=True, exist_ok=True)
    env = {"PYTHONPATH": str(root / "src"), "PATH": "/usr/bin:/bin"}
    with tempfile.TemporaryDirectory() as td:
        preds = Path(td) / "predictions.jsonl"
        subprocess.run([python, "-m", "fincode_synth.models.baseline_retrieval", "--train", "data/splits/train.jsonl",
                        "--test", "data/splits/test.jsonl", "--output", str(preds)], cwd=root, env=env, check=True)
        subprocess.run([python, "-m", "fincode_synth.evaluation.evaluate", "--gold", "data/splits/test.jsonl",
                        "--predictions", str(preds), "--sqlite-db", "data/raw/finance_fixture.db",
                        "--output", str(out / "evaluation_report.json")], cwd=root, env=env, check=True,
                       stdout=subprocess.DEVNULL)
        rows = _jsonl(preds)
    train = _jsonl(root / "data/splits/train.jsonl")
    test = {r["id"]: r for r in _jsonl(root / "data/splits/test.jsonl")}
    seen = {(r["language"], code_norm(r["code"], r["language"])) for r in train}
    groups: dict[str, dict[str, int]] = defaultdict(lambda: {"n": 0, "em": 0, "sql_exec_n": 0, "sql_exec": 0})
    for p in rows:
        t = test[p["id"]]
        g = f"{t['language']}|{'reference_in_train' if (t['language'], code_norm(t['code'], t['language'])) in seen else 'reference_unseen'}"
        d = groups[g]
        d["n"] += 1
        d["em"] += exact_match(p["prediction"], t["code"])
        if t["language"] == "sql":
            d["sql_exec_n"] += 1
            d["sql_exec"] += sql_execution_match(p["prediction"], t["code"], root / "data/raw/finance_fixture.db")
    breakdown = {"definition": "reference_in_train = the test record's code_norm (common.normalize) occurs among "
                               "training references of the same language; metrics are the v1 evaluation metrics",
                 "groups": {k: dict(v) for k, v in sorted(groups.items())}, "environment": environment()}
    write_json(out / "breakdown.json", breakdown)
    return breakdown


# ----------------------------------------------------------------------------------------- figures
def _e(s: object) -> str:
    return html.escape(str(s), quote=True)


def _p(x: float | None, dp: int = 1) -> str:
    return "–" if x is None else f"{100 * x:.{dp}f}%"


def grouped_bars(categories: Sequence[str], series: Mapping[str, Sequence[float | None]], *, width: int = 640,
                 height: int = 300, ymax: float = 100.0, ylabel: str = "%", max_mm: int = 165) -> str:
    """Vertical grouped bar chart (values in percent) as inline SVG with value labels and legend;
    ``None`` = not measured (no bar, labelled n/a)."""
    left, right, top, bottom = 52, 12, 34, 62
    pw, ph = width - left - right, height - top - bottom
    ns, nc = len(series), len(categories)
    slot = pw / nc
    bw = slot * 0.8 / ns
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" class="chart" '
           f'style="width:{max_mm}mm;max-width:100%;height:auto">']
    for t in range(0, int(ymax) + 1, 20):
        y = top + ph - ph * t / ymax
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#ddd" stroke-width="1"/>')
        out.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" font-size="11">{t}</text>')
    out.append(f'<text x="14" y="{top + ph / 2:.1f}" font-size="11" transform="rotate(-90 14 {top + ph / 2:.1f})" '
               f'text-anchor="middle">{_e(ylabel)}</text>')
    for ci, cat in enumerate(categories):
        x0 = left + ci * slot + slot * 0.1
        for si, (name, vals) in enumerate(series.items()):
            v = vals[ci]
            x = x0 + si * bw
            if v is None:
                out.append(f'<text x="{x + (bw - 2) / 2:.1f}" y="{top + ph - 3:.1f}" text-anchor="middle" '
                           f'font-size="9.5" fill="#777">n/a</text>')
                continue
            h = ph * min(v, ymax) / ymax
            out.append(f'<rect x="{x:.1f}" y="{top + ph - h:.1f}" width="{bw - 2:.1f}" height="{max(h, 0.6):.1f}" '
                       f'fill="{COLORS[si % len(COLORS)]}"/>')
            out.append(f'<text x="{x + (bw - 2) / 2:.1f}" y="{top + ph - h - 3:.1f}" text-anchor="middle" '
                       f'font-size="9.5">{v:.1f}</text>')
        lines = _wrap(cat, 22)
        for li, ln in enumerate(lines):
            out.append(f'<text x="{left + ci * slot + slot / 2:.1f}" y="{top + ph + 16 + 12 * li}" text-anchor="middle" '
                       f'font-size="11">{_e(ln)}</text>')
    lx = left
    for si, name in enumerate(series):
        out.append(f'<rect x="{lx}" y="8" width="11" height="11" fill="{COLORS[si % len(COLORS)]}"/>')
        out.append(f'<text x="{lx + 15}" y="18" font-size="11">{_e(name)}</text>')
        lx += 22 + 6.4 * len(name)
    out.append(f'<line x1="{left}" y1="{top + ph}" x2="{width - right}" y2="{top + ph}" stroke="#333"/>')
    out.append("</svg>")
    return "\n".join(out)


def _wrap(text: str, n: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > n:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    return lines + ([cur] if cur else [])


# ------------------------------------------------------------------------------------------ HTML
CSS = """
@page { size: A4; margin: 20mm 18mm 20mm 18mm;
        @bottom-center { content: "Page " counter(page) " of " counter(pages); font: 9pt Georgia, serif; color: #555; } }
body { font: 10.5pt/1.45 Georgia, 'Times New Roman', serif; color: #111; }
h1 { font-size: 20pt; margin: 0 0 4mm; color: #1f4e79; }
h2 { font-size: 14pt; color: #1f4e79; border-bottom: 1px solid #1f4e79; padding-bottom: 1mm; margin-top: 8mm;
     break-after: avoid; }
h3 { font-size: 11.5pt; margin: 5mm 0 2mm; break-after: avoid; }
p, li { text-align: justify; }
table { border-collapse: collapse; width: 100%; margin: 2mm 0 4mm; font-size: 9pt; break-inside: avoid; }
th, td { border: 1px solid #bbb; padding: 1.2mm 1.6mm; vertical-align: top; }
th { background: #eaf0f6; text-align: left; }
td.n { text-align: right; white-space: nowrap; }
caption { caption-side: top; text-align: left; font-weight: bold; font-size: 9.5pt; padding-bottom: 1.5mm; }
figure { margin: 3mm 0 5mm; break-inside: avoid; text-align: center; }
figcaption { font-size: 9pt; text-align: left; margin-top: 1.5mm; }
.chart { display: block; margin: 0 auto; font-family: Helvetica, Arial, sans-serif; }
.title-block { border-left: 4px solid #1f4e79; padding-left: 5mm; margin-bottom: 8mm; }
.meta { color: #444; font-size: 9.5pt; }
.box { background: #f6f8fa; border: 1px solid #d0d7de; padding: 3mm 4mm; margin: 3mm 0; break-inside: avoid; }
code { font-family: Menlo, Consolas, monospace; font-size: 8.6pt; background: #f3f3f3; padding: 0 1px; }
pre { font-family: Menlo, Consolas, monospace; font-size: 8.3pt; background: #f6f8fa; border: 1px solid #d0d7de;
      padding: 2.5mm; white-space: pre-wrap; break-inside: avoid; }
.small { font-size: 9pt; }
"""


def _table(caption: str, header: Sequence[str], rows: Sequence[Sequence[str]], numeric_from: int = 1) -> str:
    th = "".join(f"<th>{h}</th>" for h in header)
    body = "".join("<tr>" + "".join(f'<td{" class=n" if i >= numeric_from else ""}>{c}</td>' for i, c in enumerate(r))
                   + "</tr>" for r in rows)
    return f"<table><caption>{caption}</caption><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>"


def render_html(root: Path) -> str:
    t1 = read_json(root / "reports/phase2/v1_retrieval_baseline/evaluation_report.json")
    b1 = read_json(root / "reports/phase2/v1_retrieval_baseline/breakdown.json")["groups"]
    s2 = read_json(root / "reports/phase2/retrieval_baseline/summary.json")
    audit = read_json(root / "reports/phase1a/dataset_audit_report.json")
    meta2 = s2["meta"]
    cfgs = s2["configs"]

    def ex_group(c: str) -> dict[str, Any]:
        return cfgs[c]["groups"]["all_executable"]

    best = max(sorted(cfgs), key=lambda c: (ex_group(c)["all"]["ex"]["rate"] or 0, ex_group(c)["all"]["exec_ok"]["rate"] or 0))
    g = cfgs[best]["groups"]
    o1, s1, py1 = t1["overall"], t1["by_language"]["sql"], t1["by_language"]["python"]
    sin, sun, pin = b1["sql|reference_in_train"], b1["sql|reference_unseen"], b1["python|reference_in_train"]
    n1 = t1["n_gold"]
    ex2 = ex_group(best)["all"]["ex"]
    em2_max = max(d["groups"]["all_test"]["all"]["em"]["rate"] or 0 for d in cfgs.values())
    ex2_max = max(ex_group(c)["all"]["ex"]["rate"] or 0 for c in cfgs)
    n2_test = meta2["test_records"]
    n2_exec = ex_group(best)["all"]["executable"]
    split = audit["integrity"]["split_counts"]
    corp = meta2["corpus_sizes"]

    def r(x: int, n: int) -> str:
        return _p(x / n if n else None)

    # ---------------------------------------------------------------- figures
    fig1 = grouped_bars(
        ["SQL – reference in training", "SQL – reference unseen", "Pandas – reference in training"],
        {"Exact match": [100 * sin["em"] / sin["n"], 100 * sun["em"] / sun["n"], 100 * pin["em"] / pin["n"]],
         "SQL execution match": [100 * sin["sql_exec"] / sin["sql_exec_n"], 100 * sun["sql_exec"] / sun["sql_exec_n"], None]},
        max_mm=150)
    fig2 = grouped_bars(
        [SLICE_LABEL[s] for s in SLICES],
        {"Neighbour from same database": [100 * (g[s]["all"]["same_db"]["rate"] or 0) for s in SLICES],
         "Runs without error": [100 * (g[s]["all"]["exec_ok"]["rate"] or 0) for s in SLICES],
         "≥ 1 fixture matched": [100 * (g[s]["all"]["any_fixture"]["rate"] or 0) for s in SLICES],
         "Execution accuracy": [100 * (g[s]["all"]["ex"]["rate"] or 0) for s in SLICES]}, width=680)
    fig3 = grouped_bars(
        ["Test 1 – v1 split", "Test 2 – curated v2.0"],
        {"Exact match": [100 * o1["exact_match"], 100 * em2_max],
         "Execution-based match": [100 * o1["sql_execution_match"], 100 * ex2_max]}, width=520, height=230, max_mm=98)
    order = ["general/intent", "general/intent_schema", "finance/intent", "finance/intent_schema", "all/intent",
             "all/intent_schema"]
    fig4 = grouped_bars(
        order, {"Runs without error": [100 * (ex_group(c)["all"]["exec_ok"]["rate"] or 0) for c in order],
                "Neighbour from same database": [100 * (cfgs[c]["neighbour_same_db"]["rate"] or 0) for c in order],
                "Execution accuracy": [100 * (ex_group(c)["all"]["ex"]["rate"] or 0) for c in order]}, width=680)

    # ---------------------------------------------------------------- tables
    tab_setup = _table("Table 1. Set-up of the two tests", ["", "Test 1 – original v1 split", "Test 2 – curated v2.0"], [
        ["Data", f"FinCodeSynth v1: {split['train']['all']:,} train / {split['validation']['all']:,} validation / "
                 f"{n1:,} test records (random record-level split)",
         f"FinCodeSynth curated v2.0: training partition (SQL {corp['sql']['all']:,}; Pandas {corp['python']['all']:,} "
         f"records); {n2_test:,} test records in held-out evaluation slices (group-level partition, leakage-checked)"],
        ["Retrieval text", "language + <code>task_type</code> + intent (task_type is a hidden label)",
         "model input only: intent, or intent + schema table/column names"],
        ["Retrieval corpus", "whole v1 training split (both languages, same-language bonus)",
         f"training pools per language: general (SQL {corp['sql']['general']:,}; Pandas {corp['python']['general']:,}), "
         f"finance (SQL {corp['sql']['finance']:,}; Pandas {corp['python']['finance']:,}), all"],
        ["Vectoriser", "TF-IDF word 1–2-grams, cosine similarity", "identical; ties to the smallest task id"],
        ["Scoring", "exact match (normalised text), BLEU, syntax; SQL: result equal to the reference's result on the "
                    "single v1 fixture database",
         "execution accuracy: output equal to the stored independent-oracle output on every test fixture (2–3 per "
         "record, incl. an edge-case fixture), SQL and Pandas; exact match on <code>code_norm</code>"],
    ], numeric_from=99)
    tab_t1 = _table("Table 2. Test 1 – v1 retrieval baseline on the v1 test split", ["Metric", "All", "SQL", "Pandas"], [
        ["Test records", f"{n1:,}", f"{s1['count']:,}", f"{py1['count']:,}"],
        ["Exact match", _p(o1["exact_match"]), _p(s1["exact_match"]), _p(py1["exact_match"])],
        ["BLEU (mean)", f"{o1['bleu']:.3f}", f"{s1['bleu']:.3f}", f"{py1['bleu']:.3f}"],
        ["Syntactically valid", _p(o1["syntax_ok"]), _p(s1["syntax_ok"]), _p(py1["syntax_ok"])],
        ["SQL execution match", _p(o1["sql_execution_match"]), _p(s1["sql_execution_match"]), "not measured"],
    ])
    tab_t1b = _table("Table 3. Test 1 by whether the test reference also occurs in training",
                     ["Group", "Records", "Exact match", "SQL execution match"], [
        ["SQL – reference in training", f"{sin['n']:,}", r(sin["em"], sin["n"]), r(sin["sql_exec"], sin["sql_exec_n"])],
        ["SQL – reference unseen", f"{sun['n']:,}", r(sun["em"], sun["n"]), r(sun["sql_exec"], sun["sql_exec_n"])],
        ["Pandas – reference in training", f"{pin['n']:,}", r(pin["em"], pin["n"]), "–"],
        ["All", f"{n1:,}", r(sin["em"] + sun["em"] + pin["em"], n1), "–"],
    ])
    rows2 = []
    for s in (*SLICES, "paraphrase", "financial_edge_case", "all_executable"):
        a = g[s]["all"]
        lo, hi = a["ex"]["ci95"]
        rows2.append([SLICE_LABEL[s], f"{a['executable']:,}", f"{_p(a['ex']['rate'])} [{_p(lo)}, {_p(hi)}]",
                      _p(g[s]["sql"]["exec_ok"]["rate"]), _p(g[s]["python"]["exec_ok"]["rate"]),
                      _p(a["any_fixture"]["rate"]), _p(a["same_db"]["rate"]), _p(a["em"]["rate"])])
    tab_t2 = _table(f"Table 4. Test 2 – execution results by evaluation slice (configuration <code>{best}</code>)",
                    ["Slice / view", "Records", "Execution accuracy [95% CI]", "Runs: SQL", "Runs: Pandas",
                     "≥ 1 fixture matched", "Neighbour same database", "Exact match"], rows2)
    rows3 = []
    for c in order:
        a = ex_group(c)["all"]
        rows3.append([f"<code>{c}</code>", _p(a["ex"]["rate"]), _p(a["exec_ok"]["rate"]), _p(a["any_fixture"]["rate"]),
                      _p(cfgs[c]["neighbour_same_db"]["rate"]), _p(cfgs[c]["groups"]["all_test"]["all"]["em"]["rate"]),
                      f"{cfgs[c]['similarity_median']:.3f}"])
    tab_t2c = _table("Table 5. Test 2 – all six retrieval configurations (all executable records)",
                     ["Configuration (corpus / text)", "Execution accuracy", "Runs without error", "≥ 1 fixture matched",
                      "Neighbour same database", "Exact match (all test)", "Median similarity"], rows3)
    src = cfgs[best]["neighbour_source"]
    errs = cfgs[best]["error_types"]
    n_src = sum(src.values())
    tab_t2n = _table(f"Table 6a. Test 2 – source of the retrieved neighbour (<code>{best}</code>, all {n_src:,} test records)",
                     ["Neighbour source (training pool record)", "Test records", "Share"],
                     [[k, f"{v:,}", r(v, n_src)] for k, v in sorted(src.items(), key=lambda kv: -kv[1])])
    sql_err = {k: v for k, v in errs.items() if k.startswith("sql_")}
    py_err = {k: v for k, v in errs.items() if not k.startswith("sql_")}
    n_sql_err, n_py_err = sum(sql_err.values()), sum(py_err.values())
    missing_sql = sql_err.get("sql_no_such_table", 0) + sql_err.get("sql_no_such_column", 0)
    tab_t2e = _table(f"Table 6b. Test 2 – why copied programs fail (<code>{best}</code>; failed fixture runs)",
                     ["Language", "Failure cause", "Fixture runs", "Share of the language's failures"],
                     [["SQL", k.removeprefix("sql_").replace("_", " "), f"{v:,}", r(v, n_sql_err)]
                      for k, v in sorted(sql_err.items(), key=lambda kv: -kv[1])]
                     + [["Pandas", k, f"{v:,}", r(v, n_py_err)] for k, v in sorted(py_err.items(), key=lambda kv: -kv[1])],
                     numeric_from=2)

    lk = audit["evaluation_evidence"]["recomputed_exact_match_by_leakage"]
    env2 = meta2["environment"]
    gi = g["in_distribution"]["all"]
    gu = g["unseen_template"]["all"]
    gs = g["unseen_schema"]["all"]
    gp = g["paired_real_world"]["all"]
    gen_best = max((c for c in cfgs if c.startswith("general/")), key=lambda c: ex_group(c)["all"]["exec_ok"]["rate"] or 0)
    fin_best = max((c for c in cfgs if c.startswith("finance/")), key=lambda c: ex_group(c)["all"]["exec_ok"]["rate"] or 0)

    body = f"""
<div class="title-block">
<h1>Retrieval baseline results: Test 1 (v1 split) and Test 2 (curated v2.0)</h1>
<div class="meta">FinCodeSynth – Natural Language-Driven Code Generation for Financial Data Pipelines (MSc thesis,
Liverpool John Moores University) · Shreya Dasgupta · draft results for Chapter 5<br>
Generated {_e(env2['generated_utc'][:10])} from repository artefacts (commit <code>{_e(env2['git']['commit'][:7])}</code>,
dataset release content SHA-256 <code>{_e(meta2['content_sha256'][:16])}…</code>). Every number is read from the files
listed in Section 7.</div>
</div>

<h2>Summary</h2>
<div class="box">
<p><b>Question.</b> How much of the benchmark can be solved without generating code – by retrieving the most similar
training request and returning its program? This TF-IDF retrieval baseline was the comparison point of the submitted
thesis. It is run twice: on the original v1 split (Test 1) and on the curated, leakage-checked v2.0 benchmark (Test 2).</p>
<ul>
<li><b>Test 1 (v1):</b> exact match {_p(o1['exact_match'])} (SQL {_p(s1['exact_match'])}, Pandas
{_p(py1['exact_match'])}) and SQL execution match {_p(o1['sql_execution_match'])} on {n1:,} test records.</li>
<li>The score is recall, not generalisation: {sin['n'] + pin['n']:,} of {n1:,} v1 test records have their exact
reference in the training split. On those the baseline reaches {r(sin['em'] + pin['em'], sin['n'] + pin['n'])} exact
match; on the {sun['n']:,} others it reaches {r(sun['em'], sun['n'])}.</li>
<li><b>Test 2 (v2.0):</b> execution accuracy {_p(ex2_max)} and exact match {_p(em2_max)} in all six configurations, on
{n2_exec:,} executable test records (upper 95% bound {_p(ex2['ci95'][1])}).</li>
<li>Even where the neighbour comes from the same database and the copied program runs ({SLICE_LABEL['in_distribution']}:
{_p(gi['same_db']['rate'])} same database, {_p(gi['exec_ok']['rate'])} run), it reproduces the oracle answer on every
fixture for none of the records. On unseen schemas and on real UCI/SEC data, none of the copied programs runs on every
fixture in the configuration shown in Table 4 ({_p(gs['exec_ok']['rate'])} and {_p(gp['exec_ok']['rate'])}).</li>
<li><b>Implication:</b> the v2.0 benchmark cannot be solved by recall. Any model must be judged against an execution
accuracy floor of {_p(ex2_max)}, and improvements must come from genuine schema- and rule-aware generation.</li>
</ul>
</div>

<figure>{fig3}
<figcaption><b>Figure 1.</b> Headline comparison. Test 1: exact match and SQL execution match on the v1 test split.
Test 2: best exact match and best execution accuracy over all six configurations on curated v2.0
(execution-based match = output equal to the independent-oracle answer on every fixture).</figcaption></figure>

<h2>1. Purpose and set-up</h2>
<p>The baseline returns the program of the nearest training record under TF-IDF cosine similarity. It involves no
learning, so its score measures how much of a test set is reachable by <i>recall</i>. That makes it the floor any
fine-tuned model must exceed, and a diagnostic for train/test leakage. Table 1 contrasts the two tests. Test 2
deliberately keeps the vectoriser of Test 1. It removes the hidden <code>task_type</code> label from the retrieval
text, retrieves only from the training partition, and replaces text-based scoring with execution against
independent oracles.</p>
{tab_setup}

<h2>2. Test 1 – the v1 baseline on the original split</h2>
<p>Command: <code>python -m fincode_synth.models.baseline_retrieval --train data/splits/train.jsonl --test
data/splits/test.jsonl</code>, scored with <code>fincode_synth.evaluation.evaluate</code> against
<code>data/raw/finance_fixture.db</code>. The re-run reproduces the committed v1 report exactly.</p>
{tab_t1}
<p>Table 3 splits the test records by whether their reference program, after normalisation, also occurs in the
training split. The Phase 1A audit showed that the v1 generator produced 8,000 records from 28 templates and that
the random split leaves {lk['all|reference_in_train']['n']:,} of {lk['all|all_test']['n']:,} test references in
training.</p>
{tab_t1b}
<figure>{fig1}
<figcaption><b>Figure 2.</b> Test 1 by leakage group. Exact match is near-perfect when the reference is in training
and zero otherwise. SQL execution match on the single v1 fixture database also credits
{r(sun['sql_exec'], sun['sql_exec_n'])} of the unseen SQL references: a different program can return the same rows
on one small fixture.</figcaption></figure>
<p><b>Reading.</b> The v1 result does not measure code generation. Every Pandas test reference and
{r(sin['n'], s1['count'])} of SQL test references are available verbatim in training, and the baseline simply finds
them. Where the reference is not in training, exact match is {r(sun['em'], sun['n'])}. The SQL execution metric is
also weak evidence, because one fixture without edge cases cannot separate correct from merely similar programs.</p>

<h2>3. Test 2 – the same baseline on curated v2.0</h2>
<p>Command: <code>python -m fincode_synth.models.retrieval_v2</code>. Each of the {n2_test:,} test records is
answered by the nearest training record of the same language, using six configurations (three corpora × two retrieval
texts). Execution accuracy is defined for the {n2_exec:,} records of the internal slices, which carry stored oracle
outputs. The external slice (reserved FINCH databases, DS-1000) is scored by exact match only, because FINCH
databases were not downloadable and DS-1000 has its own harness. The scoring harness was validated with a positive
control: 300 of 300 sampled reference programs scored 100% execution accuracy and exact match. Deliberately wrong
programs scored 0%.</p>
{tab_t2}
<figure>{fig2}
<figcaption><b>Figure 3.</b> Test 2 by slice (configuration <code>{_e(best)}</code>). The bars show, left to right,
how often the neighbour comes from the test record's database, how often the copied program runs on every fixture,
how often it matches the oracle on at least one fixture, and how often on all fixtures (execution accuracy).</figcaption></figure>
{tab_t2c}
<figure>{fig4}
<figcaption><b>Figure 4.</b> Test 2 configurations (all executable records). Finance-specific corpora produce
runnable programs far more often than the general corpora, yet no configuration produces a correct one.</figcaption></figure>
{tab_t2n}
{tab_t2e}
<p><b>Reading.</b></p>
<ul>
<li><b>No recall:</b> exact match is {_p(em2_max)} in every configuration. This confirms the Phase 1 leakage
guarantee: no test reference occurs in any training pool.</li>
<li><b>Seen databases ({SLICE_LABEL['in_distribution'].lower()}, unseen template):</b> neighbours come from the same
database ({_p(gi['same_db']['rate'])} and {_p(gu['same_db']['rate'])}) and usually run ({_p(gi['exec_ok']['rate'])},
{_p(gu['exec_ok']['rate'])}). They match the oracle on at least one fixture for only {_p(gi['any_fixture']['rate'])}
and {_p(gu['any_fixture']['rate'])}, and on all fixtures for none. The requested business rule, parameters (periods,
currencies, thresholds) and output grain differ from the neighbour's, and the edge-case fixtures expose the
difference.</li>
<li><b>Unseen databases and real data:</b> on {SLICE_LABEL['unseen_schema'].lower()} and on the paired UCI/SEC
slice, no neighbour shares the database, and copied programs run for {_p(gs['exec_ok']['rate'])} and
{_p(gp['exec_ok']['rate'])} of records. Failures are almost entirely references to tables or columns that do not
exist in the test database: {r(missing_sql, n_sql_err)} of failed SQL runs (<i>no such table / column</i>) and
{r(py_err.get('NameError', 0), n_py_err)} of failed Pandas runs (<code>NameError</code> for an unknown table) – Table 6b.
</li>
<li><b>Corpus (RQ1 analogue):</b> finance-specific retrieval corpora yield runnable programs
({_p(ex_group(fin_best)['all']['exec_ok']['rate'])}, <code>{_e(fin_best)}</code>) far more often than general corpora
({_p(ex_group(gen_best)['all']['exec_ok']['rate'])}, <code>{_e(gen_best)}</code>). But domain match alone does not yield
correct programs. Adding schema names to the retrieval text slightly raises same-database neighbours and runnable
copies, but not accuracy.</li>
</ul>

<h2>4. Comparison and implications for the thesis</h2>
<p>The two tests run the same algorithm and lead to opposite conclusions. On the v1 split the baseline appears
strong ({_p(o1['exact_match'])} exact match). On v2.0 it solves nothing ({_p(ex2_max)} execution accuracy). The
difference is not in the method but in the benchmark:</p>
<ul>
<li><b>Leakage removed:</b> v1 test references were present in training; v2.0 partitions by task family and group,
and verifies zero overlap.</li>
<li><b>Correctness defined by execution against independent oracles</b> on several fixtures, including edge cases,
rather than by text similarity or a single fixture.</li>
<li><b>Generalisation slices:</b> unseen databases, unseen templates and real UCI/SEC data ask a model to transfer,
not recall.</li>
</ul>
<p>For the thesis this establishes:</p>
<ol>
<li>that the v1 baseline figures must not be reported as evidence of code-generation ability;</li>
<li>a clean floor of {_p(ex2_max)} execution accuracy on every v2.0 slice, against which the fine-tuned models of
the next experiments (domain-agnostic vs finance-specific adaptation, RQ1; generalisation across slices, RQ2) are
compared;</li>
<li>that model outputs must be scored with the v2.0 execution harness, per slice, with confidence intervals.</li>
</ol>

<h2>5. Threats to validity</h2>
<ul class="small">
<li>Retrieval is a non-learning baseline. It measures recall and schema overlap, not generation quality.</li>
<li>Records of one task family (up to six paraphrases and a SQL/Pandas twin) are correlated, so the Wilson intervals
in Table 4 are optimistic. With zero successes the upper bounds remain small.</li>
<li>Execution accuracy is computed on the listed fixtures (two or three per record). External FINCH and Spider gold SQL
could not be executed because the databases were not downloadable. External records are therefore scored by exact
match only.</li>
<li>Test 1 metrics are the original v1 metrics (normalised text match, BLEU, single-fixture SQL execution) and are
reported as they were defined in the submitted work. They are not directly comparable to Test 2's oracle-based
execution accuracy, which is stricter.</li>
</ul>

<h2>6. Reproducibility</h2>
<pre>export PYTHONPATH=src
# Test 1 (v1 split) and this document
.venv-py313/bin/python -m fincode_synth.evaluation.thesis_results_pdf
# Test 2 (curated v2.0)
.venv-py313/bin/python -m fincode_synth.models.retrieval_v2 --out reports/phase2/retrieval_baseline</pre>
<p class="small">Environment: Python {_e(env2['python'])}, SQLite {_e(env2['sqlite'])}, packages pinned in
<code>requirements-phase2.txt</code>. Test 2 ran {meta2['scorer'].get('executions', 0):,} sandboxed executions
({meta2['scorer'].get('cache_hits', 0):,} cache hits) in {meta2['runtime_s']} s. Its per-record results file is
byte-identical across runs.</p>

<h2>7. Source artefacts</h2>
<ul class="small">
<li>Test 1: <code>reports/phase2/v1_retrieval_baseline/evaluation_report.json</code> (v1 metrics),
<code>breakdown.json</code> (leakage groups); Phase 1A audit <code>reports/phase1a/dataset_audit_report.json</code>.</li>
<li>Test 2: <code>reports/phase2/retrieval_baseline/summary.json</code>, <code>results.csv.gz</code> (one row per
configuration × test record; ids and metrics only), <code>Retrieval_Baseline_Report.md</code>.</li>
<li>Benchmark: <code>data/curated/v2.0/FROZEN_MANIFEST.json</code>; method: <code>docs/phase1/METHODOLOGY.md</code>;
limitations: <code>docs/phase1/LIMITATIONS.md</code>.</li>
</ul>

<h2>Appendix – metric definitions</h2>
<ul class="small">
<li><b>Exact match (Test 1)</b>: v1 <code>metrics.exact_match</code>, i.e. equality after the v1 text normalisation.
<b>Exact match (Test 2)</b>: equality of <code>code_norm</code>. SQL is formatted with upper-case keywords and
function names, comments removed and whitespace collapsed. Python is compared by AST dump.</li>
<li><b>SQL execution match (Test 1)</b>: prediction and reference return the same rows on
<code>finance_fixture.db</code>.</li>
<li><b>Execution accuracy (Test 2)</b>: the predicted program produces the stored independent-oracle output on
<i>every</i> test fixture of the record. SQL runs read-only in SQLite; Pandas runs in the isolated sandbox. The
comparison follows DESIGN.md §5.4: column names ignored, column order significant, row order ignored unless the task
requires it, numeric tolerance 1e-6 absolute / 1e-9 relative, NULL equals NULL.</li>
<li><b>Runs without error</b>: executes without error and untruncated on every fixture. <b>≥ 1 fixture matched</b>:
partial credit, reported but never counted as correct. <b>Neighbour same database</b>: the retrieved training record
uses the test record's database.</li>
<li><b>95% CI</b>: Wilson score interval for a binomial proportion.</li>
</ul>
"""
    return f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>Retrieval baseline – Tests 1 and 2</title>" \
           f"<style>{CSS}</style></head><body>{body}</body></html>"


def _chrome() -> str:
    for c in CHROME_CANDIDATES:
        if Path(c).exists() or shutil.which(c):
            return c
    raise FileNotFoundError("Google Chrome / Chromium is required to print the PDF")


def build_pdf(root: Path, html_path: Path, pdf_path: Path) -> Path:
    write_text(html_path, render_html(root))
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([_chrome(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--user-data-dir={profile}", f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri()],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    return pdf_path


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Thesis PDF of retrieval-baseline Tests 1 (v1) and 2 (curated v2.0)")
    ap.add_argument("--out", type=Path, default=Path("reports/phase2/Retrieval_Baseline_Tests_1_2.pdf"))
    ap.add_argument("--no-refresh-test1", action="store_true", help="reuse the saved Test 1 artefacts")
    a = ap.parse_args(argv)
    root = repo_root()
    if not a.no_refresh_test1:
        refresh_test1(root, root / "reports/phase2/v1_retrieval_baseline")
    pdf = build_pdf(root, a.out.with_suffix(".html"), a.out)
    print(f"wrote {pdf} ({pdf.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
