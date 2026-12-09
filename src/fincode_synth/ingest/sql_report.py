"""Profiles, figures and the cross-source summary for the SQL sources of deliverable 1B.

* :func:`profile_source` – counts per group/split/database, question and SQL length statistics,
  SQL feature profile (``sql_common.sql_features``), approximate Spider hardness, task labels and
  a seeded sample of three records per group (quoted for documentation only; attribution in the
  report).
* ``python -m fincode_synth.ingest.sql_report`` – reads the per-source profile/validation JSON
  and ``overlap_summary.json`` from ``reports/phase1b/sql_sources/`` and writes the SVG figures
  plus ``sql_sources_summary.json`` (the numbers quoted by ``SQL_Sources_Ingestion_Report.md``).
"""
from __future__ import annotations

import argparse
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..common.env import environment
from ..common.io import read_json, write_json
from ..eda import svgchart
from . import sql_common as sc

REPORTS = sc.ROOT / "reports" / "phase1b" / "sql_sources"
FIG = REPORTS / "figures"
FEATURES = ("has_join", "has_where", "has_group_by", "has_having", "has_order_by", "has_limit", "has_aggregate",
            "has_nested", "has_set_op", "has_distinct", "has_case", "has_like", "has_or", "has_date_fn",
            "time_relative", "has_window", "has_cte")


def _words(text: str) -> int:
    return len(text.split())


def profile_source(source_id: str, items: Sequence[Mapping[str, Any]], *, samples_per_group: int = 3,
                   seed: int = 20251208) -> dict[str, Any]:
    """``items``: ``{"id", "question", "sql", "group", "split", "db_id"[, "difficulty_label",
    "hardness_official"]}`` (raw rows, before filtering)."""
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for it in items:
        groups[it["group"]].append(it)
    out: dict[str, Any] = {"source": source_id, "counts": {
        "total": len(items),
        "by_group": sc.counter_dict(Counter(it["group"] for it in items)),
        "by_group_split": sc.counter_dict(Counter(f"{it['group']}/{it['split']}" for it in items)),
        "by_db": sc.counter_dict(Counter(f"{it['group']}/{it['db_id']}" for it in items)),
        "databases_per_group": {g: len({it["db_id"] for it in v}) for g, v in sorted(groups.items())},
    }}
    lengths, feats_out, hard, cats, types, labels, samples, agreement = {}, {}, {}, {}, {}, {}, {}, {}
    rng = random.Random(seed)
    for g, rows in sorted(groups.items()) + [("_all", list(items))]:
        feats = [sc.sql_features(r["sql"]) for r in rows]
        lengths[g] = {"question_chars": sc.length_stats([len(r["question"]) for r in rows]),
                      "question_words": sc.length_stats([_words(r["question"]) for r in rows]),
                      "sql_chars": sc.length_stats([len(r["sql"]) for r in rows]),
                      "sql_tokens": sc.length_stats([f["n_tokens"] for f in feats])}
        n = max(len(rows), 1)
        feats_out[g] = {k: {"count": sum(1 for f in feats if f[k]), "pct": round(100 * sum(1 for f in feats if f[k]) / n, 2)}
                        for k in FEATURES}
        feats_out[g]["mean_joins"] = round(sum(f["n_joins"] + f["n_comma_joins"] for f in feats) / n, 3)
        feats_out[g]["mean_aggregates"] = round(sum(f["n_aggregates"] for f in feats) / n, 3)
        feats_out[g]["mean_subqueries"] = round(sum(f["n_subqueries"] for f in feats) / n, 3)
        approx = [sc.approx_hardness(f) for f in feats]
        hard[g] = sc.counter_dict(Counter(approx))
        lab = [sc.classify_task(f) for f in feats]
        types[g] = dict(list(sc.counter_dict(Counter(t for t, _ in lab)).items())[:15])
        cats[g] = sc.counter_dict(Counter(c for _, c in lab))
        if rows and "difficulty_label" in rows[0]:
            labels[g] = sc.counter_dict(Counter(r["difficulty_label"] for r in rows))
        if rows and rows[0].get("hardness_official"):
            off = [r["hardness_official"] for r in rows]
            m = sc.HARDNESS_TO_DIFFICULTY
            agreement[g] = {"official": sc.counter_dict(Counter(off)),
                            "agree_4_level": round(sum(a == b for a, b in zip(off, approx)) / n, 4),
                            "agree_3_level": round(sum(m[a] == m[b] for a, b in zip(off, approx)) / n, 4)}
        if g != "_all":
            pick = rng.sample(rows, min(samples_per_group, len(rows)))
            samples[g] = [{"id": r["id"], "db_id": r["db_id"], "split": r["split"], "question": r["question"],
                           "sql": r["sql"]} for r in sorted(pick, key=lambda r: str(r["id"]))]
    out.update({"lengths": lengths, "sql_features": feats_out, "approx_spider_hardness": hard,
                "task_category": cats, "task_type_top15": types, "samples": samples,
                "samples_note": "Quoted for format documentation only (attribution: see manifest citation)."})
    if labels:
        out["source_difficulty_labels"] = labels
    if agreement:
        out["hardness_agreement"] = agreement
    out["environment"] = environment(seed=seed)
    return out


# ------------------------------------------------------------------------------- figures
def _group_label(source: str, group: str) -> str:
    return {"book_sql": "FINCH-BookSQL", "bull": "FINCH-BULL", "spider": "FINCH-Spider", "bird": "FINCH-BIRD"}.get(
        group, f"{source.capitalize()}-{group}") if source == "finch" else f"Spider-{group}"


def build_figures_and_summary() -> dict[str, Any]:
    fp = read_json(REPORTS / "finch_profile.json")
    sp = read_json(REPORTS / "spider_profile.json")
    fv = read_json(REPORTS / "finch_validation.json")
    sv = read_json(REPORTS / "spider_validation.json")
    ov = read_json(REPORTS / "overlap_summary.json") if (REPORTS / "overlap_summary.json").exists() else {}
    FIG.mkdir(parents=True, exist_ok=True)
    figs = []

    def save(name: str, svg_fn, *a, **k) -> None:
        svg_fn(*a, path=FIG / name, **k)
        figs.append(f"figures/{name}")

    save("finch_composition_by_origin.svg", svgchart.bar_chart,
         {_group_label("finch", g): v for g, v in fp["counts"]["by_group"].items()},
         "FINCH rows by origin dataset (raw, n = %s)" % f"{fp['counts']['total']:,}", xlabel="NL–SQL pairs", sort=True)
    non_book = {k.split("/", 1)[1] + f" ({k.split('/')[0]})": v for k, v in fp["counts"]["by_db"].items()
                if not k.startswith("book_sql/")}
    save("finch_composition_by_db_excl_booksql.svg", svgchart.bar_chart, non_book,
         "FINCH rows per database excluding BookSQL (raw)", xlabel="NL–SQL pairs", sort=True, width=860)
    save("spider_composition_by_split.svg", svgchart.bar_chart, sp["counts"]["by_group_split"],
         "Spider rows by split (HF xlangai/spider)", xlabel="NL–SQL pairs")
    feat_rows = {}
    labels = {f: f.replace("has_", "") for f in ("has_join", "has_where", "has_group_by", "has_order_by", "has_limit",
                                                    "has_aggregate", "has_nested", "has_set_op", "has_date_fn",
                                                    "time_relative")}
    for src, prof in (("finch", fp), ("spider", sp)):
        for g, fe in prof["sql_features"].items():
            if g == "_all":
                continue
            feat_rows[_group_label(src, g)] = {lab: fe[f]["pct"] for f, lab in labels.items()}
    feat_by_feature = {lab: {grp: feat_rows[grp][lab] for grp in feat_rows} for lab in labels.values()}
    save("sql_feature_profile.svg", svgchart.grouped_bar_chart, feat_by_feature,
         "SQL feature profile (% of raw queries containing the feature)", width=1100, ylabel="% of queries")
    grps = list(feat_rows)
    save("sql_feature_heatmap.svg", svgchart.heatmap, grps, list(labels.values()),
         [[feat_rows[g][lab] for lab in labels.values()] for g in grps], "SQL feature prevalence (%)", fmt="{:.1f}")
    diff = {}
    for src, prof in (("finch", fp), ("spider", sp)):
        for g, h in prof["approx_spider_hardness"].items():
            if g == "_all":
                continue
            m = Counter()
            for k, v in h.items():
                m[sc.HARDNESS_TO_DIFFICULTY[k]] += v
            diff[_group_label(src, g)] = {k: m.get(k, 0) for k in ("basic", "intermediate", "advanced")}
    save("difficulty_distribution.svg", svgchart.grouped_bar_chart, diff,
         "Difficulty (Spider hardness rule → basic/intermediate/advanced), raw rows", stacked=True, ylabel="rows")
    funnel = ov.get("funnel", {})
    if funnel:
        save("raw_valid_dedup_funnel.svg", svgchart.grouped_bar_chart,
             {g: {k: v[k] for k in ("raw", "valid", "dedup_exact", "after_cross_source") if k in v} for g, v in funnel.items()},
             "Raw → valid → deduplicated rows per source group", width=980, ylabel="rows")
    summary = {
        "figures": figs,
        "finch": {"raw": fv["raw"], "valid": fv["valid"], "rejected": fv["rejected"],
                  "rejection_reasons": fv["rejection_reasons"], "explain_mode": fv["explain_mode"],
                  "executed": fv["executed"], "repaired_records": fv["repaired_records"],
                  "time_relative_records": fv["time_relative_records"]},
        "spider": {"raw": sv["raw"], "valid": sv["valid"], "rejected": sv["rejected"],
                   "rejection_reasons": sv["rejection_reasons"], "explain_mode": sv["explain_mode"],
                   "executed": sv["executed"]},
        "overlap": {k: ov.get(k) for k in ("funnel", "cross_source", "within_source", "near_duplicates",
                                           "recommendations") if k in ov},
        "environment": environment(),
    }
    write_json(REPORTS / "sql_sources_summary.json", summary)
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fincode_synth.ingest.sql_report",
                                 description="Build SVG figures and sql_sources_summary.json for the SQL sources.")
    ap.parse_args(argv)
    s = build_figures_and_summary()
    print(f"wrote {len(s['figures'])} figures and {sc.rel(REPORTS / 'sql_sources_summary.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
