"""Machine-readable evidence and the Markdown report of deliverable 1E (``reports/phase1e/``).

* ``quality_gate_report.csv`` – source × gate × outcome × evidence counts, with the outcomes the
  source's profile allows; ``quality_gate_summary.json`` – per source × gate outcome counts and
  exclusions by stage and reason.
* ``exclusions.csv.gz`` – every excluded record (task id, source, stage, reason), except records
  that were simply not drawn by a quota (counted in ``dedup_report.json``).
* ``dedup_report.json`` – funnel per source / origin and the reports of every dedup stage.
* ``split_summary.csv`` – corpus × partition × pool/slice × language × domain × category × difficulty.
* ``leakage_report.csv`` – check × key × slice × pool overlaps (all must be 0).
* ``curation_summary.json`` – final table, advisory targets, verification results.
* ``figures/curated_records_by_pool.svg`` and ``Curation_Report.md``.
"""
from __future__ import annotations

import csv
import gzip
import io
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..common.env import environment
from ..common.io import write_csv, write_json, write_text
from ..eda.svgchart import grouped_bar_chart
from .config import Config
from .gates import GATES, allowed
from .items import Item
from .leakage import FIELDS as LEAK_FIELDS

__all__ = ["Funnel", "write_reports"]


class Funnel:
    """Kept-record counts per source and per (source, origin) after every stage."""

    def __init__(self) -> None:
        self.stages: list[str] = []
        self.by_source: dict[str, dict[str, int]] = {}
        self.by_origin: dict[str, dict[str, int]] = {}

    def snap(self, stage: str, items: Sequence[Item]) -> None:
        self.stages.append(stage)
        self.by_source[stage] = dict(sorted(Counter(it.source for it in items if it.kept).items()))
        self.by_origin[stage] = dict(sorted(Counter(f"{it.source}|{it.origin}" for it in items if it.kept).items()))

    def table(self, which: str = "source") -> dict[str, dict[str, int]]:
        data = self.by_source if which == "source" else self.by_origin
        keys = sorted({k for s in self.stages for k in data[s]} | set(data[self.stages[0]]))
        return {k: {s: data[s].get(k, 0) for s in self.stages} for k in keys}


def _reason_class(reason: str) -> str:
    parts = reason.split(":")
    if parts[0] in ("duplicate", "leakage", "conflict") and len(parts) >= 2:
        return ":".join(parts[:2])
    return reason


def _write_gz_csv(path: Path, rows: Sequence[Mapping[str, Any]], fields: Sequence[str]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(fields), lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, compresslevel=9, mtime=0) as gz:
        gz.write(buf.getvalue().encode("utf-8"))


def _fmt(n: Any) -> str:
    return f"{n:,}" if isinstance(n, int) else str(n)


def write_reports(items: Sequence[Item], cfg: Config, *, stats: Mapping[str, Any], funnel: Funnel,
                  stages: Mapping[str, Any], leak_rows: Sequence[Mapping[str, Any]], manifest: Mapping[str, Any] | None,
                  verify_problems: Sequence[str] | None, rebuild: Mapping[str, Any] | None,
                  runtime_s: float | None = None) -> dict[str, Any]:
    out = cfg.path(cfg.splits["output"]["reports_dir"])
    out.mkdir(parents=True, exist_ok=True)
    env = environment(cfg.seed, cfg.root)
    kept = [it for it in items if it.kept]

    # ---------------------------------------------------------------- quality gates
    qrows: Counter = Counter()
    per_src_gate: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    for it in items:
        for g in GATES:
            o = it.gates.get(g, "not_verified")
            ev = (it.gate_notes.get(g) or "").split(":")[0] if g in ("syntax", "schema_validity", "execution",
                                                                   "financial_correctness") else ""
            qrows[(it.source, g, o, ev)] += 1
            per_src_gate[it.source][g][o] += 1
    qcsv = []
    for (src, g, o, ev), n in sorted(qrows.items()):
        qcsv.append({"source": src, "gate": g, "outcome": o, "evidence": ev, "records": n,
                     "allowed_training": "|".join(allowed(cfg.rules, src, g, "training")),
                     "allowed_evaluation": "|".join(allowed(cfg.rules, src, g, "evaluation")),
                     "outcome_allowed_in_training": o in allowed(cfg.rules, src, g, "training")})
    write_csv(out / "quality_gate_report.csv", qcsv, ["source", "gate", "outcome", "evidence", "records",
                                                      "allowed_training", "allowed_evaluation",
                                                      "outcome_allowed_in_training"])
    excl: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    for it in items:
        if not it.kept:
            excl[it.source][it.stage or "?"][_reason_class(it.excluded or "")] += 1
    q_summary = {
        "environment": env,
        "gate_order": list(GATES),
        "profiles": cfg.rules["source_profiles"],
        "gate_outcomes": {s: {g: dict(sorted(c.items())) for g, c in gs.items()} for s, gs in sorted(per_src_gate.items())},
        "gate_outcomes_curated": _gate_counts(kept),
        "exclusions": {s: {st: dict(sorted(c.items())) for st, c in sts.items()} for s, sts in sorted(excl.items())},
        "reexecution": stats.get("reverify"),
        "explain_rechecks": stats.get("explain_calls"),
        "deterministic_agreement_with_1B": _det_agreement(items),
    }
    write_json(out / "quality_gate_summary.json", q_summary)
    ex_rows = [{"task_id": it.task_id, "source": it.source, "origin": it.origin, "stage": it.stage, "reason": it.excluded}
               for it in sorted(items, key=lambda x: x.task_id)
               if not it.kept and not (it.excluded or "").startswith("quota:")]
    _write_gz_csv(out / "exclusions.csv.gz", ex_rows, ["task_id", "source", "origin", "stage", "reason"])

    # ---------------------------------------------------------------------- dedup
    dedup_rep = {"environment": env, "funnel_by_source": funnel.table("source"),
                 "funnel_by_origin": funnel.table("origin"), "stages": funnel.stages,
                 **{k: stages[k] for k in ("eval_intended", "gate_exclusions", "cross_source", "conflicts", "exact",
                                           "quotas", "groups") if k in stages}}
    write_json(out / "dedup_report.json", dedup_rep)

    # ---------------------------------------------------------------------- split
    srows: Counter = Counter()
    for it in kept:
        names = sorted(it.slices) if it.partition == "test" else [it.pool]
        for s in names:
            srows[(it.corpus, it.partition, it.pool, s, it.language, it.domain, it.category, it.difficulty)] += 1
    write_csv(out / "split_summary.csv",
              [{"corpus": k[0], "partition": k[1], "pool": k[2], "slice": k[3], "language": k[4], "domain": k[5],
                "task_category": k[6], "difficulty": k[7], "records": n} for k, n in sorted(srows.items())],
              ["corpus", "partition", "pool", "slice", "language", "domain", "task_category", "difficulty", "records"])
    write_csv(out / "leakage_report.csv", leak_rows, LEAK_FIELDS)

    # ---------------------------------------------------------------- summary + md
    table = _final_table(kept)
    targets = _targets(items, kept, stages)
    summary = {"environment": env, "final_table": table, "advisory_targets": targets,
               "split": stages.get("split"), "inputs": stats.get("inputs"),
               "leakage": {"rows": len(leak_rows), "nonzero": sum(1 for r in leak_rows if r["overlaps"])},
               "freeze": {"content_sha256": (manifest or {}).get("content_sha256"),
                          "files": len((manifest or {}).get("files", {})),
                          "bytes_committable": sum(f["bytes"] for f in (manifest or {}).get("files", {}).values())},
               "verify_problems": list(verify_problems or []), "external_rebuild": _rebuild_brief(rebuild),
               "runtime_seconds": runtime_s}
    write_json(out / "curation_summary.json", {k: v for k, v in summary.items() if k != "runtime_seconds"})
    chart = {}
    for pool, langs in table.items():
        chart[pool] = {lang: n for lang, n in langs.items() if lang in ("sql", "python")}
    grouped_bar_chart(chart, "FinCodeSynth v2.0 curated records by pool / evaluation slice",
                      out / "figures" / "curated_records_by_pool.svg", stacked=True, ylabel="records")
    write_text(out / "Curation_Report.md", _markdown(cfg, items, kept, stats, funnel, stages, leak_rows, manifest,
                                                     verify_problems, rebuild, table, targets))
    return summary


def _gate_counts(kept: Sequence[Item]) -> dict[str, dict[str, int]]:
    c: dict[str, Counter] = defaultdict(Counter)
    for it in kept:
        for g in GATES:
            c[g][it.gates.get(g, "not_verified")] += 1
    return {g: dict(sorted(v.items())) for g, v in c.items()}


def _det_agreement(items: Sequence[Item]) -> dict[str, int]:
    c: Counter = Counter()
    for it in items:
        if it.deterministic_recorded is None:
            continue
        mine = it.gates.get("deterministic") == "pass"
        c["agree" if mine == it.deterministic_recorded else "disagree"] += 1
    return dict(sorted(c.items()))


def _rebuild_brief(rebuild: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not rebuild:
        return None
    return {"records": rebuild["records"], "missing": len(rebuild["missing"]),
            "sha_mismatch": len(rebuild["sha_mismatch"]), "source_changed": len(rebuild["source_changed"])}


ROW_ORDER = ("general_sql.train", "general_sql.validation", "general_python.train", "general_python.validation",
             "finance_sql.train", "finance_sql.validation", "finance_python.train", "finance_python.validation",
             "eval.unseen_schema", "eval.unseen_template", "eval.in_distribution", "eval.paired_real_world",
             "eval.external", "view.paraphrase", "view.financial_edge_case")


def _final_table(kept: Sequence[Item]) -> dict[str, dict[str, int]]:
    t: dict[str, Counter] = defaultdict(Counter)
    for it in kept:
        t[it.pool][it.language] += 1
        t[it.pool][f"src:{it.source}"] += 1
        if it.partition == "test":
            for v in ("paraphrase", "financial_edge_case"):
                if v in it.slices:
                    t[f"view.{v}"][it.language] += 1
                    t[f"view.{v}"][f"src:{it.source}"] += 1
        if it.partition == "test" and "unseen_schema" in it.slices and it.pool != "eval.unseen_schema":
            t["eval.unseen_schema (incl. FINCH reserved)"][it.language] += 1
    for it in kept:
        if it.pool == "eval.unseen_schema":
            t["eval.unseen_schema (incl. FINCH reserved)"][it.language] += 1
    order = [p for p in ROW_ORDER if p in t] + sorted(p for p in t if p not in ROW_ORDER)
    return {p: dict(sorted(t[p].items())) for p in order}


def _targets(items: Sequence[Item], kept: Sequence[Item], stages: Mapping[str, Any]) -> list[dict[str, Any]]:
    def n(pred) -> int:
        return sum(1 for it in kept if pred(it))
    q = (stages.get("quotas") or {}).get("booksql", {})
    paired = [it for it in kept if it.source == "paired"]

    def paired_by(ds_sub: str, lang: str) -> int:
        return sum(1 for it in paired if ds_sub in (it.record or {}).get("source", {}).get("dataset", "").lower()
                   and it.language == lang)
    finch_nb = n(lambda it: it.source == "finch" and it.origin != "BookSQL" and it.partition != "test")
    return [
        {"target": "Spider", "advisory": 5000,
         "curated": n(lambda it: it.source == "spider"),
         "detail": f"general_sql train {n(lambda it: it.source == 'spider' and it.partition == 'train')} + "
                   f"validation (Spider dev) {n(lambda it: it.source == 'spider' and it.partition == 'validation')}"},
        {"target": "CoNaLa (Pandas-filtered)", "advisory": 3000, "curated": n(lambda it: it.source == "conala"),
         "detail": "infeasible: the R1/R2 Pandas filter yields 592 pairs at prob >= 0.5 (1B)"},
        {"target": "FINCH (non-BookSQL)", "advisory": 8000, "curated": finch_nb,
         "detail": "BULL + FINCH-Spider (22 dbs) + BIRD retails outside the reserved databases; 8,000 not reachable"},
        {"target": "BookSQL (via FINCH)", "advisory": 5000,
         "curated": n(lambda it: it.source == "finch" and it.origin == "BookSQL"),
         "detail": f"sample of {q.get('available_after_dedup', 0):,} de-duplicated rows "
                   f"({q.get('deterministic_available', 0):,} deterministic); counted once, not inside 'FINCH'"},
        {"target": "Synthetic SQL", "advisory": 2000, "curated": n(lambda it: it.source == "synthetic_v2" and it.language == "sql"),
         "detail": f"train {n(lambda it: it.source == 'synthetic_v2' and it.language == 'sql' and it.partition == 'train')}, "
                   f"validation {n(lambda it: it.source == 'synthetic_v2' and it.language == 'sql' and it.partition == 'validation')}, "
                   f"test {n(lambda it: it.source == 'synthetic_v2' and it.language == 'sql' and it.partition == 'test')}"},
        {"target": "Synthetic Python", "advisory": 2000,
         "curated": n(lambda it: it.source == "synthetic_v2" and it.language == "python"),
         "detail": f"train {n(lambda it: it.source == 'synthetic_v2' and it.language == 'python' and it.partition == 'train')}, "
                   f"validation {n(lambda it: it.source == 'synthetic_v2' and it.language == 'python' and it.partition == 'validation')}, "
                   f"test {n(lambda it: it.source == 'synthetic_v2' and it.language == 'python' and it.partition == 'test')}"},
        {"target": "UCI Online Retail II (SQL + Pandas)", "advisory": "500 + 500",
         "curated": f"{paired_by('retail', 'sql')} + {paired_by('retail', 'python')}" if paired else "pending 1D",
         "detail": "paired_real_world, evaluation only"},
        {"target": "SEC FSDS (SQL + Pandas)", "advisory": "300 + 300",
         "curated": f"{paired_by('sec', 'sql')} + {paired_by('sec', 'python')}" if paired else "pending 1D",
         "detail": "paired_real_world, evaluation only"},
    ]


# --------------------------------------------------------------------------------- markdown
def _md_table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(_fmt(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def _markdown(cfg: Config, items, kept, stats, funnel: Funnel, stages, leak_rows, manifest, verify_problems, rebuild,
              table, targets) -> str:
    sp = cfg.splits
    loaded = funnel.by_source[funnel.stages[0]]
    final = funnel.by_source[funnel.stages[-1]]
    conf = stages.get("conflicts", {})
    ex = stages.get("exact", {})
    grp = stages.get("groups", {})
    spl = stages.get("split", {})
    cross = stages.get("cross_source", {})
    q = (stages.get("quotas") or {}).get("booksql", {})
    ut = spl.get("unseen_template", {})
    idist = spl.get("in_distribution", {})
    paired_in = (stats.get("inputs") or {}).get("paired", {})
    paired_n = sum(1 for it in kept if it.source == "paired")
    nonzero = sum(1 for r in leak_rows if r["overlaps"])
    rv = stats.get("reverify") or {}
    gc = _gate_counts(kept)
    files = (manifest or {}).get("files", {})
    size_mb = sum(f["bytes"] for f in files.values()) / 1e6
    res_removed = sum((spl.get("group_resolution_removed") or {}).values())
    nd_removed = sum((spl.get("near_dup_intent_removed") or {}).values())
    nondet_eval = sum((spl.get("nondeterministic_excluded_from_evaluation") or {}).values())
    finch_flag = sum(1 for it in kept if it.source == "finch" and "nondeterministic_reference" in it.flags)
    booksql_flag = sum(1 for it in kept if it.origin == "BookSQL" and "nondeterministic_reference" in it.flags)
    edge_parts = []
    for src, label in (("synthetic_v2", "synthetic"), ("paired", "paired")):
        held = [it for it in kept if it.source == src and it.partition == "test"]
        if held:
            n_edge = sum(1 for it in held if "financial_edge_case" in it.slices)
            edge_parts.append(f"{n_edge:,} of {len(held):,} held-out {label} records ({100 * n_edge / len(held):.0f}%)")
    edge_txt = ("Because the tag marks edge-fixture coverage, not a separate task type, the view is broad: "
                + "; ".join(edge_parts) + ". Per-edge-category tags (for example `fx`, `reversals`) are kept in "
                "`curation.source_eval_tags` for finer analysis.") if edge_parts else ""
    nondet_by_src = Counter(it.source for it in kept if it.gates.get("deterministic") == "fail")
    nondet_txt = (f"{sum(nondet_by_src.values()):,} training rows ("
                  + ", ".join(f"{s} {n:,}" for s, n in sorted(nondet_by_src.items())) + ")")
    if q.get("cover_all_strata"):
        booksql_txt = (
            f"The sample first takes one row of every one of the {q.get('strata_available', 0)} skeletons, using a "
            f"deterministic row where one exists. {q.get('coverage_rows_nondeterministic', 0):,} skeletons occur only in "
            f"questions that depend on `CURRENT_DATE`, and these contribute a flagged training row each. The remaining "
            f"{q.get('sampled', 0) - q.get('coverage_rows', 0):,} seats are filled from deterministic rows, proportionally "
            f"by skeleton. In total {q.get('sampled_deterministic', 0):,} sampled rows are deterministic and "
            f"{booksql_flag:,} curated BookSQL rows carry `nondeterministic_reference`. Of the available rows, "
            f"{q.get('nondeterministic_available', 0):,} depend on `CURRENT_DATE`.")
    else:
        booksql_txt = (
            f"Every skeleton with a deterministic row is represented ({q.get('strata_sampled', 0)} of "
            f"{q.get('strata_available', 0)} skeletons), and deterministic questions are preferred "
            f"({q.get('sampled_deterministic', 0):,} sampled are deterministic; "
            f"{q.get('nondeterministic_available', 0):,} available rows depend on `CURRENT_DATE`).")
    total_kept = len(kept)
    syn_conf = sorted({it.family.split("-")[-1] for it in items if it.source == "synthetic_v2" and it.stage == "conflict"})
    syn_conf_n = sum(1 for it in items if it.source == "synthetic_v2" and it.stage == "conflict")
    syn_conf_txt = (f"Within synthetic v2, families {', '.join(f'`{f}`' for f in syn_conf)} shared an identical "
                    f"intent and schema but had different code; their {syn_conf_n} records were dropped (a 1C finding: "
                    f"variant texts that do not mention the distinguishing parameter)." if syn_conf else
                    "No synthetic v2 conflicts were found.")

    funnel_rows = []
    for src, row in funnel.table("source").items():
        funnel_rows.append([src] + [row[s] for s in funnel.stages])
    origin_rows = [[k.split("|", 1)[1], *[v[s] for s in funnel.stages]]
                   for k, v in funnel.table("origin").items() if k.startswith("finch|")]
    final_rows = []
    for pool, c in table.items():
        srcs = ", ".join(f"{k[4:]} {v:,}" for k, v in c.items() if k.startswith("src:"))
        final_rows.append([pool, c.get("sql", 0), c.get("python", 0), c.get("sql", 0) + c.get("python", 0), srcs])
    target_rows = [[t["target"], t["advisory"], t["curated"], t["detail"]] for t in targets]
    gate_rows = []
    for g in GATES:
        c = gc.get(g, {})
        gate_rows.append([g, c.get("pass", 0), c.get("not_verified", 0), c.get("not_applicable", 0), c.get("fail", 0)])
    leak_summary: Counter = Counter()
    for r in leak_rows:
        leak_summary[(r["check"], r["key"])] += r["overlaps"]
    leak_md = _md_table(["check", "key", "slices x pools checked", "total overlaps"],
                        [[c, k, sum(1 for r in leak_rows if (r["check"], r["key"]) == (c, k)), v]
                         for (c, k), v in sorted(leak_summary.items())])
    held_by_db = "; ".join(f"{db}: {', '.join(t.split('.')[-1] for t in ts)}" for db, ts in (ut.get("held_out_by_db") or {}).items())
    paired_text = (f"{paired_n:,} paired records were loaded from {', '.join(paired_in.get('paths', []))} and form "
                   f"`paired_real_world`." if paired_n else
                   "The paired benchmark (1D) was **not yet available** when this report was generated; the pipeline "
                   "treats it as optional and the lead re-runs `run.py` once `data/paired/tasks.jsonl` exists, which "
                   "re-derives every number below.")
    verify_txt = "passed (0 problems)" if verify_problems is not None and not verify_problems else \
        f"reported {len(verify_problems or [])} problem(s)"

    return f"""# Phase 1E – Validation, Deduplication, Leakage-Safe Partitioning and Benchmark Freezing

Deliverable 1E of FinCodeSynth (Option A: SQL + Pandas). Code: `src/fincode_synth/curation/`; configuration:
`configs/dataset_splits.yaml`, `configs/quality_rules.yaml`, `configs/dataset_sources.yaml` (generated from
`configs/sources/*.yaml`); outputs: `data/curated/{sp['curated_version']}/` and this folder. Every number in this
report is generated by `python -m fincode_synth.curation.run` from the evidence files beside it
(`quality_gate_report.csv`, `quality_gate_summary.json`, `dedup_report.json`, `split_summary.csv`,
`leakage_report.csv`, `curation_summary.json`, `exclusions.csv.gz`).

## 1. Why this step exists

The v1 thesis corpus was split at random at record level (70/15/15). The Phase 1A audit showed the consequence:
every Python test item and 474 of 751 SQL test items had an exact reference in training, and 73% of the content
was duplicated. A model could score well by recall alone. 1E therefore builds training and test corpora whose
evaluation slices are *provably* disjoint from training at the level each slice claims (schema, template, task
family), in which every curated record has passed documented quality gates, and whose test manifests are frozen
and checksummed.

## 2. Pipeline

1. **Load** {sum(loaded.values()):,} v2 records from {len(loaded)} sources (synthetic v2, FINCH, Spider, CoNaLa,
   MBPP, DS-1000{', paired' if paired_n else ''}). FINCH (1.5 GB) is streamed; external records are never held
   in memory and are re-read only when frozen.
2. **Quality gates** (section 3), including re-execution of all {rv.get('records_reexecuted', 0):,} internal
   references ({rv.get('executions', 0):,} distinct program × fixture runs) and an `EXPLAIN` re-check of
   {stats.get('explain_calls', 0):,} distinct external gold queries against the 1B schema-only databases.
3. **Scoping and deduplication** (section 4): cross-source rule, conflicting labels, exact duplicates, quotas.
4. **Grouping**: task families merged by union-find over shared `code_norm`, shared `prompt_schema` and
   near-duplicate links.
5. **Partitioning** (section 5): evaluation slices carved first, then train/validation, then group-level and
   near-duplicate conflict resolution.
6. **Leakage acceptance** (section 6): an independent recomputation of every overlap; the run aborts before
   freezing if any prohibited overlap remains.
7. **Freeze** (section 7) and **verification** (`freeze --verify`, which {verify_txt}).

The run is deterministic: every random choice is seeded from `seed: {cfg.seed}` in `dataset_splits.yaml`, and
running it twice yields byte-identical curated files.

## 3. Quality gates

Each record receives an outcome for each of the {len(GATES)} gates of DESIGN.md §7 (including `deterministic` and
`label_grounding`, the check that every label a reference writes into its output is stated in the model input):
`pass`, `fail`, `not_verified` (the check could not be run with the available evidence) or `not_applicable`.
Two profiles decide what is acceptable. The **internal** profile (synthetic v2, paired) requires `pass` on every
gate. The **external** profile (benchmarks) requires `pass` for provenance, syntax, metadata completeness,
reproducibility, duplicate and leakage control. It accepts `not_verified` for execution, financial correctness,
ground truth and non-degeneracy, and `not_applicable` for schema validity of placeholder schemas and for label
grounding (published benchmark text is used unchanged). The
`deterministic` gate (reference uses `CURRENT_DATE`, `'now'`, `RANDOM()`, `.now()`, unseeded sampling, …) must pass
in validation and every test slice; in training it is allowed but flagged (`nondeterministic_reference`;
{finch_flag:,} curated FINCH training records carry it).

Internal references were re-executed in the project sandbox on every fixture and compared with the stored
independent-oracle outputs: {rv.get('records_all_pass', 0):,} of {rv.get('records_reexecuted', 0):,} passed all four
execution-based gates. **External SQL was only compiled, never executed.** The FINCH and Spider SQLite databases
could not be downloaded (the corporate gateway blocks the media type), so the gold SQL was checked with `EXPLAIN`
against empty databases built from the declared schemas. This confirms syntax and name resolution, not results.
Execution is therefore recorded honestly as `not_verified`, never as `pass`. Gate outcomes of the curated records:

{_md_table(['gate', 'pass', 'not_verified', 'not_applicable', 'fail'], gate_rows)}

(`fail` on `deterministic` occurs only in training records of external sources. The per-source breakdown and
the evidence behind each outcome, such as `reexecuted`, `explain`, or `recorded`, are in `quality_gate_report.csv`.)

## 4. Scoping and deduplication

* **Cross-source rule (1B recommendation).** The 22 Spider databases that FINCH treats as financial belong to
  the finance corpus. Their {cross.get('total', 0):,} Spider train/dev copies were dropped from `general_sql`,
  so the general and finance SQL corpora are disjoint at database level. FINCH keeps its rows.
* **Conflicting labels.** These are records with the same model input (language, schema, normalised intent)
  but different `code_norm`; this is a superset of exact `prompt_schema` conflicts. {conf.get('groups', 0):,} groups
  covering {conf.get('records', 0):,} records were found ({', '.join(f'{k} {v:,}' for k, v in (conf.get('records_by_source') or {}).items())}).
  The policy keeps the strict-majority `code_norm`, counted over raw records ({conf.get('majority_groups', 0)} groups;
  {conf.get('dropped_minority', 0):,} minority records dropped), and drops the whole group otherwise
  ({conf.get('no_majority_groups', 0)} groups, {conf.get('dropped_no_majority', 0):,} records). CoNaLa is the
  exception: its "conflicts" are alternative answers to one Stack Overflow question, so one deterministic
  representative (curated first) is kept ({conf.get('dropped_alternative', 0):,} alternatives dropped). Groups
  containing a record intended for evaluation are always dropped whole. {syn_conf_txt}
* **Exact duplicates** on (language, `code_norm`, `intent_norm`), within and across sources:
  {ex.get('dropped', 0):,} records dropped in {ex.get('duplicate_groups', 0):,} groups. Almost all were BookSQL
  ({(ex.get('dropped_by_origin') or {}).get('BookSQL -> kept BookSQL', 0):,}). The representative is chosen
  deterministically: records intended for evaluation first, then source priority
  ({' > '.join(sp['dedup']['source_priority'])}), then deterministic references, then the lowest `task_id`.
  DS-1000 keeps its official composition: {len(ex.get('exempt_duplicates_kept') or [])} within-benchmark duplicate
  pairs are reported but kept.
* **BookSQL quota.** {q.get('sampled', 0):,} of {q.get('available_after_dedup', 0):,} de-duplicated BookSQL rows were
  sampled, stratified by SQL skeleton (1B `template_family_id`). {booksql_txt} The quota is applied before
  near-duplicate linking: unsampled rows belong to no pool and cannot leak.
* **Near-duplicates** use character 5-gram MinHash (128 permutations, 16 × 8 LSH bands) with every link
  confirmed by exact Jaccard ≥ {sp['near_duplicates']['threshold']}, on intents within a database and on `code_norm`
  within a language across all sources. They yielded {grp.get('near_duplicate_intent_links', 0):,} intent links and
  {grp.get('near_duplicate_code_links', 0):,} code links. Near-duplicates are **merged into one group**, not dropped. Together with
  {grp.get('exact_code_norm_merges', 0):,} shared-`code_norm` merges, {grp.get('families', 0):,} task families form
  {grp.get('groups', 0):,} groups ({grp.get('multi_family_groups', 0):,} with more than one family; largest
  {grp.get('max_families_per_group', 0)} families). These are **pre-partition** counts: the partition step later
  removes the records listed in section 5, so the frozen corpus holds slightly fewer families and groups.

Funnel by source (records kept after each stage):

{_md_table(['source', *funnel.stages], funnel_rows)}

FINCH by origin:

{_md_table(['FINCH origin', *funnel.stages], origin_rows)}

## 5. Partitioning design

The partitioning unit is the **group**, so all paraphrases and both language variants of a task always share a
partition. Evaluation slices are carved **before** train/validation, each at the level of its claim:

* `unseen_schema` holds whole synthetic databases: `{', '.join(sp['slices']['unseen_schema']['synthetic_dbs'])}`
  (retail and accounting; `retail_pos` and `gl_accounting` stay in training, so the domains are seen but
  the schemas are not). The reserved FINCH databases carry the tag too. This slice tests schema generalisation (RQ2).
* `external` holds the FINCH reserved databases, i.e. the six BIRD-origin databases recommended by 1B and the
  four Spider-test databases that do not occur in Spider train/dev, plus DS-1000 Pandas (291). It
  gives an independent, third-party comparison and prevents BIRD Mini-Dev contamination.
* `unseen_template` holds {ut.get('templates_held_out', 0)} of {ut.get('templates', 0)} templates of the remaining six
  databases ({held_by_db}). They were chosen per database by largest remainder and a seeded hash, over template
  components so no group crosses the boundary. The slice tests compositional generalisation to new task types.
* `in_distribution` is a group-level 80/10/10 split of the remaining synthetic groups ({idist.get('groups', 0)} groups;
  records: {', '.join(f'{k} {v:,}' for k, v in (idist.get('records_by_partition') or {}).items())}). Strata are database × category,
  visited round-robin and balanced by record count. The largest group of every template is anchored in train
  ({idist.get('anchor_groups', 0)} anchors), so test families come from *seen* templates. Because near-duplicates are
  merged, no test family has a training family with Jaccard ≥ 0.9 on code or intent. This slice measures
  within-template generalisation, not recall.
* `paraphrase` (view) holds held-out records whose `intent.style` is not `formal`. `financial_edge_case` (view)
  holds held-out records that 1C/1D tag `financial_edge_case`, meaning they are also scored on the edge-case
  fixture (nulls, cancellations, FX, sign conventions, reversals, …). {edge_txt}
* `paired_real_world` holds every paired SQL/Pandas record (UCI Online Retail II, SEC FSDS), evaluation only. {paired_text}

Training pools: `general_sql` = Spider train (validation = Spider dev, whose databases are disjoint);
`general_python` = CoNaLa core + MBPP (flagged `non_pandas`; validation = CoNaLa curated test + MBPP validation);
`finance_sql` = FINCH outside the reserved databases (5% group-level seeded validation, deterministic groups
only) + synthetic SQL train; `finance_python` = synthetic Pandas train. Validation is for model selection only;
no test slice may be used for tuning. A group lives in exactly one partition, the highest-priority one intended
for any member (test > validation > train): {res_removed} lower-priority records were removed. Near-duplicate
intents across schemas and languages (Jaccard ≥ 0.9) between test and validation/train, and between
validation and train, were resolved by removing the lower-priority record ({nd_removed} records).
{nondet_eval} non-deterministic records intended for evaluation were excluded.

## 6. Leakage acceptance

`fincode_synth.curation.leakage.verify` recomputes every check from the final records, independently of how the
partitions were built. It compares each validation pool and evaluation slice against every training pool, and each
evaluation slice also against every validation pool. The checks cover exact `prompt_schema`, `code_exact`,
`code_norm` and `intent_norm`; near-duplicate intents and code; disjointness at the claimed level (family, group,
database/schema, template); and the cross-language rule. **{len(leak_rows):,} checks were run; {nonzero} were non-zero.**

{leak_md}

## 7. Frozen release

`data/curated/{sp['curated_version']}/` holds {len(files)} files ({size_mb:.1f} MB, all committable):
* our own records as deterministic gzip JSONL (`mtime=0`, sorted by `task_id`, full v2 records plus a `curation`
  block with partition, pool, slices, group and tri-state gate outcomes);
* view id lists;
* licence-restricted external content **as id manifests only**. Each line holds the task id, source record id,
  partition, gate vector, SHA-256 of the curated record and SHA-256 of the source record.

`freeze --rebuild-external` reconstructs the external records bit-identically from `data/interim` into the
git-ignored `_external/` (this run: {(_rebuild_brief(rebuild) or {}).get('records', 0):,} records,
{(_rebuild_brief(rebuild) or {}).get('sha_mismatch', 0)} hash mismatches). `FROZEN_MANIFEST.json` records the
configuration hashes, per-file SHA-256, per-slice `[task_id, record SHA-256]` lists and counts; `freeze --verify`
fails on any changed byte, record, id or configuration. `content_sha256` = `{(manifest or {}).get('content_sha256', '')}`.

Final corpus ({total_kept:,} curated records):

{_md_table(['pool / slice', 'SQL', 'Python', 'total', 'sources'], final_rows)}

Advisory targets (C §8.1) versus what was curated:

{_md_table(['advisory target', 'target', 'curated', 'how it maps'], target_rows)}

The targets double-count. BookSQL is part of FINCH, so "BookSQL 5,000" is drawn from FINCH's BookSQL rows, and
"FINCH 8,000" can then only mean non-BookSQL FINCH. After de-duplication and reserving the evaluation databases
that leaves fewer than 6,000 rows, so 8,000 is unreachable. CoNaLa's 3,000 is infeasible for a Pandas-filtered
corpus (592 high-confidence pairs; a lower mined-probability threshold admits weakly aligned pairs). Spider exceeds
5,000, and `quotas.spider_train` can cap it if equal corpus sizes are needed for the RQ1 comparison.

## 8. Limitations

* **External execution not verified.** FINCH and Spider gold SQL compiles against the declared schemas, but its
  results were never computed, because the gateway blocked the database downloads. FINCH also lower-cased
  literals (1B §3). Once the databases are obtained through a policy-compliant route, re-running 1B `transform`
  and this pipeline replaces `not_verified` with observed outcomes. Nothing else changes.
* **Ground truth strength.** External records carry `gold_execution` semantics at best (DESIGN.md §6). Only the
  synthetic and paired records have independent-oracle expected outputs, which is why the headline finance
  evaluation uses them.
* **CoNaLa shortfall.** `general_python` is small and mostly MBPP plain Python, so it is a weak domain-agnostic
  Pandas baseline. This is reported, not hidden.
* **Licences.** FINCH is CC BY-NC 4.0 and its rows inherit stricter upstream terms: BookSQL is CC BY-NC-SA with a
  no-redistribution gate agreement, and Spider and BIRD rows are CC BY-SA. Only ids and hashes are committed, and
  use is non-commercial academic research with attribution. DS-1000 (CC BY-SA) is used for evaluation only.
* **Near-duplicate recall.** LSH has recall 0.9999 at J = 0.9, not 1. The independent leakage check uses the
  same family of estimators, so a pair just above the threshold could be missed in principle. Exact-key checks
  have no such caveat.
* **Determinism of external training rows.** {nondet_txt} have a clock- or randomness-dependent reference, and
  {finch_flag:,} of them are FINCH rows that use `CURRENT_DATE`. They are kept for structural coverage but flagged
  `nondeterministic_reference`, so training can filter them. No validation or test record is non-deterministic.
"""
